# 项目进度

<a id="prediction-v3-6"></a>
## 2026-12-29 · 统一预测模型选择器 `prediction_v3_6` 三轮封存评测与 `8788` 工作台接入

**研究报告与代码**　[修复与护栏报告](../results/research/prediction_selector_eval_20261229_v1/report_prediction_selector_eval.md) · [第三轮双轨校准报告](../results/research/prediction_selector_eval_20261229_v1/report_round3_calibration.md) · [阶段二复现报告](../results/research/prediction_v3_6_sealed_eval_v1/report_phase2_sealed_eval.md) · [预测包](../src/pavement_knowledge/prediction_v3_6/) · [链式清单](../configs/agent_v6/releases/workbench_prediction_v3_6_20261229_sha256.json)

1. **三轮封存期五场景评测（`prediction_selector_eval_20261229_v1`，2020–2024，零 2025 数据）。** 在独立隔离目录覆盖 A（广东全证据）、B1/B2（广东遮蔽/云罗）、C1/C2（单周期）、D（七路逐路留出冷启动）、E1/E2（多年与 50%/100% 缺路龄）五类场景，按有效车道长度加权评价：
   - **硬约束与路龄护栏（第二轮）**：对自然分支核心指标中位数施加非正增量参数化（`H`）并对 PQI 中位数取起报实测上限，PCI / 四分项最高 / PQI 中位数回升率全部归零（`gate_mono` 36/36 通过）。新增护栏修正 S（要求有效起始路龄 ≥3、跨度 ≥2 年、`a1 ≤ 0.35`、单步损耗上限 `min(8.0, 3*q95_w)`、PBI 缺下降时持平、EB 分层倍率二次限幅），`S6_HEHUIGUAN` 单周期 PQI MAE 从 `20.4059` 降至 `0.4832`（跨线里程 `303.894 → 0 km`）；云罗三年期 `B2_modified_s_guarded` 从 `14.1034` 降至 `3.6829`，`TwoStage(B4-H)` 从 `14.2381` 降至 `2.9789`；场景 D `CrossRoute_B4-H` 通过冷启动门槛（胜 5/7 路线、最差增量 `+0.0741`）。
   - **双轨跨年共形校准（第三轮）**：在保持第二轮点预测一致（PQI MAE 最大绝对差 `4.95e-10` 分）下，拆分自然轨（`C1A` 校准/验收）与观测轨（`ALL_REAL` 校准/验收），在 ≥3 年折改用严格早于起报年的跨年滚动残差（D 在 6 条供体内做跨年留一路残差）。广东 A、B1 与 D 的跨年窗口（2022–2023）共 10 个核心组合在观测轨 **10/10 落入 `[75%, 85%]`**（如 A `B4-F1-H` `81.20%`、B1 集成 `79.78%`、D `CrossRoute_B4-H` `78.73%` 且自然轨 `84.47%`）。两项真实限制保留在验收表中：首折与单周期场景缺少跨年残差（2021 首折广东均值约 `49.85%–52.50%`）；云罗正向跳升呈年度非平稳（高于上界比例从 2021 年 `2.90%` 升至 2022 年 `30.52%`、2023 年 `25.28%`）。
2. **`prediction_v3_6` 统一预测包与阶段二验证。** 新增 [prediction_v3_6/](../src/pavement_knowledge/prediction_v3_6/)（10 模块）、[prediction_v3_6.yaml](../configs/prediction_v3_6/prediction_v3_6.yaml) 与 [tests/prediction_v3_6/](../tests/prediction_v3_6/)（9 测试文件，83 项测试）。落实五项路由决策：A 默认 `B4-F1-H`、B1 默认 `Ensemble(B3-H,B4-H)`、B2 并列 `B4-H` 与 `B1_persistence` 并附跳升预警、D 用 `CrossRoute_B4-H`、多年默认 `TwoStage(B4-H)`；严格拆分 `origin_roster`、自然权重（历史养护与冲突配对置零，不丢失起报清册单元）与独立 `C2` 条件养护头；默认输出观测轨 80% 区间服务复检、平行输出自然轨 80% 区间服务敏感性，优化主路径沿用自然中位数。阶段二 `sealed_parity` 10/10 对照表逐字节一致（`max_abs_diff = 0.0`、`round3_pqi_mae_diff = 0.0`、94 行校准来源与 188 行判定全一致）；`production_strict` 完成 38 折（171,744 起报单元次、257,616 路径节点、0 丢单元、0 养护混入自然训练、`pci/core_max/pqi` 回升率均 `0.0`）；T31 云罗 PCI 同龄组内加权标准差 `0.2183–0.9888`（不同降幅 `276–1,063` 个），同时如实记录三次年度起报组内 Spearman 为负及合并 PCI MAE `3.5260` 高于持平 `3.3881` 的边界。
3. **`8788` 工作台接入与根治等幅下跌。** 增量修改 `agent_v6` 13 个模块、`decision_v4_1/template_exporter.py` 与 `app/agent_v6/` 3 个前端文件（保留 `v3_4` 默认、`v4_1` 决策，新增 `v3_6` 显式选项，不改 `agent_v5` 及优化求解核心）。在 `decision_template.py::regional_paths()` 切断 `v3_6` 对旧版 `v3.4` 全局单龄曲线 `appendix_c_modified_s_age` 缓存的读取，直接复用 `natural_paths_for_planning()`。云罗封存期 2020–2022 训练、2022→2024 规划交接实测（`TwoStage(B4-H)`）：1,310/1,310 单元全保留、244 条养护配对自然权重置零、同龄组内 PCI 降幅加权标准差 `0.2835`（首年）/ `0.9604`（两年累计）、不同降幅 `680 / 807` 个、与求解器实际节点最大差 `0`。Excel 第四张表补齐模型/校准/护栏/跳升声明，第一张表追溯列全部追加在原列后，普通规划 415 条与严格考核 401 条原有公式零变化；离线全流程（新建会话→就绪检查→训练缓存→预测→项目库→重开→复算修订→导出）通过。
4. **全量验收与链式封存。** 完整资产环境下 `pytest tests/prediction_v3_6 tests/prediction_v3_5 tests/agent_v6 tests/thesis_evaluation_v3/test_release_integrity.py` 通过 **`1,899 passed, 1 warning in 472.56s`**（`openpyxl` 默认样式提示）。新链式清单 [workbench_prediction_v3_6_20261229_sha256.json](../configs/agent_v6/releases/workbench_prediction_v3_6_20261229_sha256.json)（`15bfaddcf88452d41f77b87d9696fafd3b90b0d46c2114f38b61d0e6922b403d`，衔接 [workbench_prediction_v3_5_maskfix_20261229_sha256.json](../configs/agent_v6/releases/workbench_prediction_v3_5_maskfix_20261229_sha256.json) `5a8c246fa5aa18b63700daaefefe424aed25d7e734b88f88678a585d803998be`）登记新增 21 项、变更 17 项、移除 0 项。`verify_mainline` 返回 **`active: 985, diagnostic: 170, agent_v4: 28, client_checksums: 751, drift: []`**，`verify_archived_manifests` 返回 **9 份清单、830 项全部完整**（`all_intact: True`）。

<a id="gd-triad-v3-5"></a>
## 2026-12-29 · 广东七线三阶段预测重研与 `prediction_v3_5` 三引擎接入（Hybrid-F0 / B3 / B4）

**研究报告**　[阶段一 · 养护时点与路况变化](../results/research/gd_maint_timing_pattern_20261229_v1/report.md) · [阶段二 · 四类数据分层与开集对齐](../results/research/gd_data_stratification_alignment_20261229_v1/report.md) · [阶段三第 3 步 · 传统基准](../results/research/gd_nn_modeling_20261229_v1/step3_baselines/report_step3_baselines.md) · [阶段三第 4 步 · 神经网络验证](../results/research/gd_nn_modeling_20261229_v1/step4_neural/report_step4_neural.md) · [阶段三第 5 步 · 预注册与解封评价](../results/research/gd_nn_modeling_20261229_v1/step5_final/report_step5_final.md)

1. **阶段一（`gd_maint_timing_pattern_20261229_v1`）。** 以只读 DuckDB 与 openpyxl 逐格核验 76 份原始 `PCI/PQI` 工作簿（128,988 行），两表重叠的 60,322 行规范 `PCI` 最大绝对差为 `0`；排除 `MQI` 表与废弃字段 `修补后PCI`。按标准非重叠网格对齐 14,744 个纯沥青单元、68,162 车道年（有效 `PQI` 49,456 行；`C–F` 车道仅 `PCI` 17,644 行；隔离广云 2025 重复 2020 的 654 行）。15 项沥青病害有效、8 项全空。采用 11 通道联合评分判别 2022—2024 年 20 个孤立批次：11 批偏向检测后、2 批检测前（各 2 段）、4 批无跳变、3 批不明；2020 年 6 批均偏检测后，2025 年 2 批偏检测前、12 批（517 段）待 2026 年核实。主要工艺族超额变化中位数（扣同路同期参照）：表面处治与微表处（`1,805/837`）`PCI +4.15`、`SRI +10.455`、`RDI −0.21`；超薄罩面与磨耗层（`251/133`）`PCI +2.125`、`SRI +6.705`；就地热再生（`93/93`）`PCI +9.35`、`SRI +8.425`、`RDI +2.005`、`PQI +4.64`。空白历史 48,192 对中 6,080 对存在至少一项大幅改善，其中 3,316 对未触及 `PCI` 跳变阈值。观测前后跳变不等于因果养护效果。
2. **阶段二（`gd_data_stratification_alignment_20261229_v1`）。** 将剔除隔离行后的 52,764 对相邻年度转移 100% 互斥划入四类：`C1` 常规变化 **42,931 对**（`C1A` 常规参照 38,796，`C1B` 路年共同偏移 4,135，涵盖新博 2021→2022 `RDI +2.08/RQI +0.64`、新阳东 2024→2025 `SRI +6.54`、广云 2020→2021 `PCI +4.475` 及 2022→2023 `PCI −3.65`）、`C2` 有记录且改善明确 **2,126 对**（4 类工法：`1cm超级微表` 1,805/837、`1cm超粘磨耗层` 188/94、`2cmHET-P` 40/17、`就地热再生` 93/93）、`C3` 小样本或待核 **2,446 对**（`C3A` 43、`C3B` 513、`C3C` 1,890）、`C4` 无记录异常改善 **5,261 对**（`C4A` 疑似常规修补 809、`C4B1` 414、`C4B2` 3,234、`C4B3` 804）。开集对齐核验未过门槛：A 体制最佳随机森林工艺族 F1 为 0.703 但 `C1A` 误接收率达 10.09%（>5%），B 体制最佳逻辑回归工艺族 F1 仅 0.445（<0.70），因此第四类全部半监督权重锁定为 `0.0`。
3. **阶段三（`gd_nn_modeling_20261229_v1`，方案 B）。** 仅用 `C1A` 与 `C2` 训练，`C1B/C3/C4` 权重为 0，`C4A` 仅作外部诊断。统一预测四项核心指标 `PCI/RQI/RDI/SRI` 并按 JTG 5210 精确合成 `PQI = 0.35 PCI + 0.30 RQI + 0.15 RDI + 0.10 PBI_t + 0.10 SRI`（实测核对误差 ≤0.005 分，预测合成误差 `< 1e-6`，零越界）。完成第 3 步传统基准（`B1–B4`）、第 4 步四层渐进 PyTorch 神经网络（`N1` 残差、`N2` 特征注意力、`N3` 走廊图、`N4` 时空网络 × `F0/F1` × 3 种子 `[42, 1024, 2025]`，共 336 次 CPU 确定性训练）及第 5 步预注册组合 `Hybrid-F0`（自然衰减取 `N4-F0`、养护处治取 `N2-F0`）与一次性解封 `2024→2025` 探索性评估（11,052 对，零调参）。

| 协议 | 模型 | `C1A` 综合 MAE | 前 10% 退化捕获 | `C2` 综合 MAE | 全网综合 MAE |
|---|---|---:|---:|---:|---:|
| P1 空间 5 折（封存 41,712 对） | `Hybrid-F0` / `B3-F1` / `B4-F1` | 0.738 / 0.832 / **0.714** | 40.30% / 37.04% / **41.26%** | 1.164 / 1.153 / **1.104** | 1.009 / 1.104 / **0.994** |
| P2 年度滚动（封存 23,412 对） | `Hybrid-F0` / `B3-F1` / `B4-F1` | **0.934** / 0.954 / 0.958 | 29.95% / **33.78%** / 23.27% | **1.987** / 2.161 / 2.111 | **1.245** / 1.267 / 1.255 |
| P3 整线留出（封存 41,712 对） | `Hybrid-F0` / `B3-F1` / `B4-F1` | 1.006 / **0.951** / 1.012 | **33.03%** / 23.75% / 26.29% | **1.581** / 1.890 / 1.992 | 1.247 / **1.218** / 1.247 |
| `2024→2025` 解封探索（11,052 对） | `Hybrid-F0` / `B3-F1` / `B4-F1` / `B3-F0` | 0.967 / 0.922 / 0.933 / **0.900** | 25.09% / 25.27% / **29.93%** / 27.24% | 1.304 / **1.226** / 1.391 / 1.273 | 1.190 / 1.170 / 1.160 / **1.147** |

   - 加入交通与结构的 `F1` 在 P1 改善全部四套网络，但在 P3 陌生路线上使四套网络 `C1A` 误差均上升（+0.051 至 +0.146 分）。P1 的 `RDI/SRI` 非对称共形区间覆盖接近 80%，但 P2/P3 分布偏移下仍仅 57.2%–64.2%，核心分项平均绝对覆盖偏差分别为 15.58 和 13.29 个百分点。`2024→2025` 解封期 `Hybrid-F0` 的 `C2` 误差比 `B4-F1` 低 0.088 分（95% 区间 `[−0.173, −0.013]`），全网综合误差高于 `B3-F1`（+0.020）和 `B4-F1`（+0.031）；`C3B` 预警前 10% 富集倍数 `Hybrid-F0` 为 2.44×，`B3-F1` 为 3.19×。两项结果支持把 `Hybrid-F0` 与 `B3`、`B4` 并行保留为三引擎预测体系。

4. **`prediction_v3_5` 三引擎预测模块接入工作台与智能体。** 新增配置 [prediction_v3_5.yaml](../configs/prediction_v3_5/prediction_v3_5.yaml)、源码包 [prediction_v3_5/](../src/pavement_knowledge/prediction_v3_5/) 与测试 [tests/prediction_v3_5/](../tests/prediction_v3_5/)，并在 `agent_v6` 10 个模块与 `app/agent_v6/` 3 个界面文件做最小增量接入（+309 / −51 行）。一年期默认采用 `Hybrid-F0`（`gd_hybrid_f0_v3_5`），单次拟合同步计算并缓存 `B3`（`gd_b3_linear_v3_5`）与 `B4`（`gd_b4_lgbm_v3_5`），支持切换模型、指标（`PCI/RQI/RDI/SRI/PQI/PBI`）与 4 类已核验养护情景；2–5 年多年外推及样本不足地区项目自动沿用 `v3.4`。广东底库只读访问（2025 年起报核对：对齐面板 68,162 行、隔离 654 行、转移对 52,764 对、训练池 40,922 对与前两阶段逐条一致；冷启动三种子 17.64 s，命中缓存切换 `B4/PQI` 0.52 s、`B3/PBI` 0.46 s；独立缓存不新建 `project_dir(ROAD)`）。保留既有默认 `v3_4 + v4_1` 组合、19 工具数与冻结前缀摘要（`18c30025...`），工作台下拉框新增 `v3_5` 选项并展示三引擎同址对比表。所有预测统一标记 `knowledge_kind = "model_prediction"`，未回写事实库；SQLite 会话表自动无损迁移至支持 `v3_5`。

**验收与封存**　主目录复验：前三阶段 5 个研究套件 **`76 passed in 11.89s`**；`v3.5`、`v3.4`、`planning_v1` 与工作台回归共 **`207 passed in 328.42s`**；前端 JS 语法检查通过。新链式清单 [workbench_prediction_v3_5_20261229_sha256.json](../configs/agent_v6/releases/workbench_prediction_v3_5_20261229_sha256.json)（摘要 `c3d659a872157de8fd3d092012211770b7d7244caa4be73d1e1f3e2530bc4ada`，承接 `workbench_planning_availability_20261229_sha256.json`）登记 23 项变更，主线 **963 项**、诊断 **170 项**、Agent v4 **28 项**、客户端 **751 项**与历史 F0 九份清单 **830 项**核验均为零漂移。未重启正式 8788 服务，未提交或推送。

<a id="gd-planning-v1"></a>
## 2026-12-29 · 广东七线预测、决策与工作台四批验收

[实施报告](gd_planning_v1.md) · [原方案第 9.2 节](../results/research/gd_prediction_decision_design_20261229_v1/广东七线预测与养护决策改进方案.md) · [结果及复验](../results/research/gd_planning_upgrade_20261229_v1/README.md) · [验收汇总](../results/research/gd_planning_upgrade_20261229_v1/acceptance_final.json)

1. **同口径核算。** 2020—2025 七线合并表独立导入。14,824 个单元中可评 863.504 车道公里，不可评 619.400。考核 PQI > 90 且优等路率 > 88%。无新增养护点预测逐年已达标。保留既有工程条件后，年度和五年均选出 55 段，共 17.9 车道公里、289.4625 万元。缺项工程四段 23.575 万元计费但不计入路率。2030 可评路率 96.696%，全清册界 56.307%–98.076%。
2. **预测对照。** 57 次时间、空间及路线留出拟合，比较三种首年策略。短期模型漏判与误报方向相反，规划保留修正 S 并交付并行判定。修复可用日期冲突被当作缺失的问题，22 组实表输入与三案复算的非运行指标一致。2025 年检测结局只作探索。
3. **自下而上反求。** 由车道单元、同质区间、连续施工与工法路径生成网级方案。参考回升逐项生效，按寿命衰减并允许到期复养。广云独立反求五年 439.6375 万元，2030 年仅余 76 米，固定安排回升系数降低 5% 后差 24 米。养后证据、当地单价与预处理工程量尚待实绩确认。
4. **滚动与兼容。** 原规划工具、参数结构和编排保持不变。离线 WebKit 核对年度、五年、另存、续编、取消、切换与回退，另用模拟新检测和升级前代码生成的旧库复验。逐年分类已按当年实际选择的类别计算，重开三个库核对 96,404 条单元年度记录与 44 个 Excel 公式范围。未调用外部模型或重启正式 8788。

最终指定回归 2,485 项通过，含本机离线补测的两项 MPS 用例。[四批首版](../configs/agent_v6/releases/workbench_planning_v1_20261229_sha256.json)、[年度分类](../configs/agent_v6/releases/workbench_annual_classes_20261229_sha256.json)、[资料时点](../configs/agent_v6/releases/workbench_planning_availability_20261229_sha256.json) 三份清单相继登记，主线 952 项及 F0 九份 830 项均无漂移。试排金额仅为现有条件下的网级估算，未做独立工程盲评、签发或外部报送。

<a id="v6-engineering-acceptance"></a>
## 2026-12-29 · 养护工程师测评四阶段合验（8788）

**范围**　接续下方 Phase 1，按[四阶段验收明细](agent_v6_engineering_acceptance.md)处理 P0 三项、P1 十一项、P2 七项和 P3 三项。详情包括按桩复核、技术等级预填与确认、实测与预测口径、预防和修复排程、反求、费用、Excel、续编与会话恢复。

**实测**　独立端口、临时工程和真实 WebKit。广云 27 表、七线 127 表和七线合并表各保存年度与五年版本并核对六本 Excel。七线分表与合并表每版逐桩核对 14,824 个单元，年度 240 段、19,999,185 元，五年 448 段、44,818,435 元，分表五年为限时可行解，差距约 0.02221%。锁定首年后 300 个单元和 9,998,610 元不变，2027 年压到 50 万元时安排 493,750 元。限定本次可评里程和候选集，五年逐年优良路率至少 98% 且均值至少 95 的最低测算额为 5,870,625 元。

**复验**　指定三套测试共 2,333 项全部通过。其中隔离环境 2,331 项通过，2 项因设备访问受限跳过，均已在本机 Apple MPS 使用离线权重补测通过。单独运行旧版地区导入、管理、V5.5 导入与隐私测试，129 项全部通过。首次合验失败的两项缓存测试已纳入本轮，另有新增乱序回归。前端 6 个脚本通过语法检查。[本地复验包](../results/research/engineer_ux_improvements_20261228_v1/README.md)保留聚合统计和只读复核脚本。62 道原问输入误拦 0 次，重点场景经页面复验，未向真实 Qwen 发送该批资料。所有拟安排仍待项目工程核验。

**封存**　[四阶段改进清单](../configs/agent_v6/releases/workbench_engineering_20261228_sha256.json)承接第一阶段并记录 67 项变更。[本地缓存修订清单](../configs/agent_v6/releases/workbench_forecast_cache_20261228_sha256.json)再次增量登记 3 个模块及 1 个测试文件。[预算核账修订清单](../configs/agent_v6/releases/workbench_budget_review_20261228_sha256.json)补充年度与金额读法、选版和只读加权核对。主线 924 项、诊断 170 项、Agent v4 共 28 项、客户端 751 项和 F0 九份 830 项无漂移。旧清单保留，未提交或推送。

<a id="v6-workbench-phase1"></a>
## 2026-12-28 · 8788 工作台 Phase 1（仅三项 P0）

**问题与处理**　[验收明细及文件清单](agent_v6_phase1_acceptance.md)对应第一人称测评的 P0-01 至 P0-03。解决缺少公路技术等级列时建库受阻、重复确认造成冲突、年度与总预算混用、安全标记矛盾、导出遗漏隔离单元的问题。工作台新建默认 v3.4 + v4.1，保留无版本 API、旧下拉选项和提示摘要。v4.1 试编可按原版本复算、保存、分页回读和导出。默认不加标线清洗附加费。

**三组临时项目**　检测基年 2025 年。广云 27 份、七路合表及 94 份分表仅用预填等级即可试排。2026 年上限 2,000 万元，依次为 134、240、240 段。2026–2030 总额 5,000 万元且每年上限 1,000 万元，依次为 198、447、446 段，均为限时可行解，未证实最优。六份方案预览和保存版对账一致，安全专项与分年缺项无矛盾，均为研究试编。

**核验**　决策 v4.1 与 Agent V6 `2132 passed, 1 warning in 691.83s (0:11:31)`。发布契约单独 `60 passed in 4.02s`，V5 区域与项目管理 `45 passed in 7.50s`。工作区清单 [workbench_phase1_20261228_sha256.json](../configs/agent_v6/releases/workbench_phase1_20261228_sha256.json) 单列开工时 33 项差异，父清单和 176 个历史产物摘要不变，主线 888 项与 F0 九份清单 830 项均零漂移。未提交、未推送。

<a id="plan-b-guangyun"></a>
## 2026-12-28 · Plan B 地区自然衰减预测与逐年养护对照

**预测口径**　地区 v3.4 每次仅使用截止年已完成的配对。三态模型保留往年习惯参考和回升概率。首年在非回升样本上按组外预测的留存概率做稳定化 IPCW，概率下限 0.05、权重上限 10。加权 CatBoost 分别估计损失发生概率、正损失均值和分位数，PCHIP 与 POT 表示下尾，样本不足时用非回升条件分布或持平。PQI 按分项联合抽样合成，本地分位数和 CQR 上界受基期约束。多年曲线剔除回升至少 2 分的配对，在原名册权重上叠加按评分段计算的非回升留存权重。缓存结构升为 2。

**广东只读核验**　广云项目带回收站标记，未恢复原项目。2020–2025 年的 8,952 条年度记录在临时副本中计算。原项目 18 个文件的摘要前后一致。首年冷启动同时拟合两条路径用时 11.38 秒，另外三次缓存查询用时 0.13–0.16 秒。下表均为预测，尚无 2026–2030 年的实测检验。

| 指标 | 可预测单元 | 基期均值 | 一年期全项目 / 首屏 15 段 | 往年习惯 | 多年曲线首年减一年期 | 2030 年无养护 |
|---|---:|---:|---:|---:|---:|---:|
| PCI | 1,412 | 91.95 | 88.67 / 90.03 | 92.32 | −1.81 | 56.98 |
| PQI | 706 | 92.92 | 90.94 / 90.92 | 92.72 | −0.21 | 78.39 |

四组预测单调性违反均为 0。PCI 与 PQI 历史配对分别有 7,132 和 3,566 对，回升比例分别为 38.99% 和 44.81%，其中至少 2 分的回升分别有 2,123 和 651 对。工作台分开说明纠偏、隐性养护候选及概率、习惯与自然均值差、小幅回升噪声。评分回升不能确认施工或证明因果养护净效应。

**决策边界**　原始资料缺公路等级，五年梯度治差安排 0 段。只读核对广云路线、起终点与车道数后，另在内存中按高速公路等级、不设预算上限验证。该情景拟安排 190 个施工段、1,215 个单元、121.588 km。1,215 条 PCI 和 610 条有效 PQI 轨迹均在实施年跃升、次年再衰减。按有效长度加权的 2030 年全网无养护 / 实施方案均值为 PCI 56.99 / 66.43、PQI 78.39 / 83.97。逐年汇总在筛选后、分页前计算，样段定位只在本地视图提供。Excel 列及公式保持原样。

**验收与封存**　Node 语法检查通过，指定预测、决策、工作台回归分别通过 52、371、290 项，共 713 项，0 失败。离线横向基准富知识层中位数 MAE 2.110、均值 RMSE 4.537，优于各自然曲线对照。已检查 DOM 交互与离线 SVG 渲染，未核验完整浏览器布局。默认 19 工具及两项默认哈希保持原值，旧会话通过重启恢复测试。旧主线锁报告 33 个活动文件差异，其中 20 个在任务启动前已存在。176 项发布产物及 9 份 F0 清单的 830 项均无漂移。本次工作尚未重新封存或发布。

## 阶段总览与快速索引（截至 2026-12-25）

> **阅读提示**　按时间正序追加。最新记录见 [Prediction v3.3](#prediction-v3-3)、[Knowledge v4.2](#knowledge-v4-2) 和 [Agent V6.3.1](#agent-v63-five-year)。历史记录见 [S03 沥青检测资料与版本回执](#agent-s03-workbench)，此前为 [S02 只读查询与真实步骤](#agent-s02-workbench)、[S01 交互评审](#agent-s01-review) 和 [V5.5 多表导入与交互编排](#agent-v55-multisource)。上一批评测见 [R21](#agent-v55-r21)，此前为 [V5.5 第十八批随机样本](#v55-r182026-12-20)，另见 [V5.5 各批对照](agent_v5_5.md#开发测评记录) 和 [V5.5 第七批随机样本](#agent-v55-r07-20261220)，此前为 [V5.5 第六批随机样本](#agent-v55-r06-20261220)，此前为 [V5.5 第五批随机样本](#agent-v55-r05-20261220)，此前为 [V5.5 第四批随机样本](#agent-v55-r04-20261220)，此前为 [V5.5 第三批随机样本](#agent-v55-r03-20261220)，此前为 [V5.5 随机评测与交叉复核](#agent-v55-r02-20261220)，此前为 [V5.3 评审修复与复验](#agent-v53-review-20261217)，此前为 [V5.3 地区规划与人工确认](#agent-v53-20261217)、[V5.2 对话快捷命令](#agent-v5-slash-20261217)、[V5.2 自主决策闭环](#agent-v5-decision-loop-20261217)、[V5.2 地区养护对策与四模型比选](#agent-v5-portfolio-v2-20261217)、[V5.2 路段级养护排序](#agent-v5-segment-20261216)、[V5.2 项目命名与回收站](#agent-v5-projects-20261216)、[V5.2 中间缺年与五年养护规划](#agent-v5-planning-20261216)、[V5.2 多年度项目、路况分析与地区资料](#agent-v5-regional-20261216)、[V5.2 地区数据中文匹配](#agent-v5-import-20261216)、[Agent V5.2 独立运行与资料缺项处理](#agent-v5-standalone-20261216)、[V5.2 工具问答与规划](#agent-v5-2-20261216)，首次发布见 [Agent V5 终验](#agent-v5-release-20261215)，前序见 [Agent F5.3 工作台与双版本对照](#agent-f53-20261215)、[F5.1 与 F5.2 离线验收](#agent-f51-f52-20261215)，基线见 [Agent F5.0 回放报告](../results/research/agent_v5/baseline_v4/v4_baseline_report.md)，历史追踪见 [Agent V4 运行追踪](#agent-v4-tracing-20261215)。当前使用根目录 `.venv/bin/python`，历史记录保留执行时环境。日常核验用 Phase E 的 `--verify-only`，同时检查主线、9 份 F0 清单及冻结的专家包。

| 演进批次 | 日期 | 关键产物 / 登记 Run ID | 核心验收摘要 | 详情跳转 / 报告 |
|---|---|---|---|---|
| **规范图谱与检索 v2** | 2026-12-05 | 快照 `normative_43df5514ef262a276bc6a38e`、`databases/p7_index_v2` | 3,036 节点 / 5,182 边 / 445 LLM 候选边 / 4 节点 LangGraph RAG | [独立规范知识图谱](#2026-12-05独立规范知识图谱) · [分块升级与编排](#2026-12-05分块升级常驻-mps-模型服务langchaindeepseek-编排与图谱候选抽取) |
| **四类知识贡献测评与签核** | 2026-12-06 — 12-07 | 正式 96 题×7 组、Path A Stage 2、`42` 条款边 + `5` 规则签核 | 留出 D 21/24 vs A 4/24；核心隔离审计 `frozen_drift: []` | [全流程测评](#2026-12-06-四类知识贡献实验全流程测评与本地复核) · [Stage 2](#2026-12-07-path-a-stage-2-实时评估完成) · [批量签核](#2026-12-07-项目负责人批量签核) |
| **性能预测 Pred-S0—S4 与五年 Markov** | 2026-12-07 — 12-11 | `asphalt_panel_v1.parquet`（53,490 跃迁）、`runtime_models_{2023,2024}.pkl`、`markov_5yr_planning` | 2024→2025 锁定盲测 `M3-KG-STMTN` PCI MAE `1.6590`；Pred-S4 136 项通过；Markov 113 项通过 | [Pred-S0/S1](#2026-12-07-性能预测层-pred-s0-与-pred-s1双模态面板构建树模型与-k1k2-验证) · [Pred-S3](#2026-12-07-性能预测层-pred-s320242025-封存测试集一次性锁定评测时空稳健性与论文图表产出) · [Pred-S4](#2026-12-07-性能预测层-pred-s4可追溯预测服务前瞻规则预筛demo-工作区与论文实验总装交付) · [五年 Markov](#2026-12-11-路网级五年衰减预测原型方法二协变量驱动非齐次马尔可夫链) |
| **F0 审计、Batch 2–4 与广云清洗** | 2026-12-12 | `knowledge_v3`（26 规则）、`prediction_v2`（52,836 跃迁）、`markov_5yr_v2`、`api_v2` | 丢弃广云 `654` 条异常 2025 观测；Dual-LLM 盲审 `agreement=1.0`；304 项通过 | [F0 审计](#2026-12-12-第-1-批整改f0-只读审计与结论校准) · [Batch 2](#2026-12-12-第-2-批整改知识层-v3-核心缺陷修复与统一契约) · [Batch 4](#batch-4markov-v2区间感知规范预筛与统一-apiui-v22026-12-12) · [广云丢弃与双盲](#追加整改双模型独立盲审评分与广云同值段丢弃处理2026-12-12) |
| **S1 前置与 H0–H4 决策流** | 2026-12-12 | `decision_api.py`（S1）、`H1=f8b202fe88d975c1b9989609` → `H2=3589abc3c4096ac303594ea2` → `H3=2e799c11c7cdaab49317d590` → `H4=9ade9a628cb8d594f43b4e3d` | 14,824 主网格 / 14,090 运营 / 388 预防候选 / 310 计价 / 78 专项；联合 533 项通过 | [S1 前置](#2026-12-12-agent-编排前置整改验收) · [H0](#2026-12-12-h0-养护-agent-运行基础) · [H1](#2026-12-12-h1-只读取证与全网对账) · [H2](#2026-12-12-h2-路面技术状况与养护需求分析) · [H3](#2026-12-12-h3-养护投资与项目组合) · [H4](#2026-12-12-h4-动态项目库与年度养护建议) |
| **Agent 评价与对话工作室 C1–C6/V2.2** | 2026-12-13 | `agent_client`（8771 端口，15 基础 + 14 专业工具）、`agent_client_evaluation`（`20261213` + `V2/V2.1/V2.2`） | C6 48 题 432 次封存（561/561 校验）；V2.2 C6 回归 15/16、新题 W 4/6；专家盲评待审 | [综合联调](#2026-12-13-agent-系统综合联调与智能性评价) · [对话工作室](#2026-12-13-本地养护决策对话工作室) · [C5 交付](#2026-12-13-c5-专业调查项目库与年度讨论稿) · [C6 与 V2.2](#2026-12-13-c6-冻结研究收尾与后续客户端优化) |
| **Phase 1–4 隔离科研升级** | 2026-12-13 | `knowledge_v4` · `prediction_v3`（Phase 2b）· `decision_v2` · `agent_v3`（未替换线上服务） | `v4` 27 规则/44 边零失配；`v3` 联合覆盖 84.54%；`decision_v2` 500 万覆盖 34,996.62 m²；`agent_v3` 253 轮回放拦截降至 5 轮、联合 396 项通过 | [Phase 1 Knowledge v4](#2026-12-13-phase-1--knowledge-v4) · [Phase 2b Prediction v3](#2026-12-13-phase-2b--prediction-v3) · [Phase 3 Decision v2](#2026-12-13-phase-3--decision-v2) · [Phase 4 Agent v3](#2026-12-13-phase-4--agent-v3) |
| **Phase A 规范筛查与组合补测** | 2026-12-14 | `knowledge_v4_1` | 127 处原文核验通过，169,080 个单元工法对，未暴露题命中 56/61 个必需组 | [Phase A 报告](../results/research/knowledge_v4_1/knowledge_v4_1_report.md) · [验收](#2026-12-14-phase-a--knowledge-v41) |
| **Phase B 概率预测与五年敏感性** | 2026-12-14 | `prediction_v3_1` · `markov_5yr_v2_1` | 11,052 条已解封回放，已知低分回退覆盖 30/38，留一路 5/7 胜持续性 | [Phase B 报告](../results/research/prediction_v3_1/pred_v3_1_report.md) · [验收](#2026-12-14-phase-b--年度概率预测-v31-与五年删失敏感性-v21) |
| **Phase C 连片养护决策** | 2026-12-14 | `decision_v3` 隔离研究与六张工程台账 | 两种连片模式共 24 档，均无非豁免短段。等支出上限下 2 档严格改善，22 档持平 | [Phase C 报告](../results/research/decision_v3/decision_v3_report.md) · [工程台账](../results/research/decision_v3/ledgers/) · [验收](#2026-12-14-phase-c--decision-v3) |
| **Phase D 只读养护研究台** | 2026-12-14 | `research_v3_ui` · `ui_audit_v3` | 7 条实际路线与 3 条合成路线联测，28 项专项通过 | [Phase D 报告](../results/research/ui_audit_v3/ui_audit_v3_report.md) · [验收](#2026-12-14--phase-d-只读养护研究台) |
| **Phase E 论文评价和独立盲评** | 2026-12-14 | `thesis_evaluation_v3` | 九项实验，四层合成迁移，六图双格式，60 对规范题、14 对排程题待独立评阅 | [Phase E 报告](../results/research/thesis_evaluation_v3/thesis_evaluation_v3_report.md) · [验收](#2026-12-14-phase-e--thesis-evaluation-v3) |
| **主线 P0 与 P1 整改** | 2026-12-15 | 六份重建清单、原始快照、Agent 离线复核 | 14,090 单元分流，61 个施工段，复审前联合 411 项通过，复审后定向 204 项通过，零漂移 | [执行与验收](#remediation-20261215) · [逐文件差异](remediation_20261215_files.md) |
| **Phase F 独立运行** | 2026-12-16 | Agent V5.2 · `agent_v5` · 8782 | 移除旧版代码，独立 PCI 8 项通过，离线和模拟各 19 通过、0 失败、11 待评 | [迁移与离线核验](#agent-v5-standalone-20261216) |
| **Phase F 地区导入** | 2026-12-16 | Agent V5.2 中文字段匹配 | 5 张年度表分别导入，缺测与零值分开保留，支持查看原表分级 | [操作和回归](#agent-v5-import-20261216) |
| **Phase F 地区分析** | 2026-12-16 | Agent V5.2 多年路况与本地资料 | 5 张年度表合并复核，按范围查询全量实测和五年 PCI 情景，按资料来源定位复核单元 | [操作、模型边界与核验](#agent-v5-regional-20261216) |
| **Phase F 地区规划** | 2026-12-16 | Agent V5.2 项目参数、插值审计与多期优化 | 单年空缺按原实测补值，逐年预测轨迹用于年度或五年规划，核验分年预算、路率、成本与碳排放 | [方法](agent_v5_five_year_planning.md) · [验收](#agent-v5-planning-20261216) |
| **Phase F 项目管理** | 2026-12-16 | Agent V5.2 地区项目命名、重复导入与回收站 | 保留内部编号，改名或恢复时核对版本，已删除项目名称可复用 | [操作与验收](#agent-v5-projects-20261216) |
| **Phase F 路段排序** | 2026-12-16 | 允许车道、结构类别和面积待核 | 需求初筛、SMAA-2 与施工计价分开核验 | [操作与验收](#agent-v5-segment-20261216) |
| **Phase F 养护对策与多目标规划** | 2026-12-17 | Agent V5.2 · 地区项目库 v2 | 工法证据、四种衰减、分方向目标及同年双方案试排 | [操作和数学口径](agent_v5_portfolio_v2.md) · [验收](#agent-v5-portfolio-v2-20261217) |
| **Phase F 自主决策闭环** | 2026-12-17 | Agent V5.2 · `decision_loop_v1` | 模型回看、候选覆盖诊断、约束内调整、对照曲线、两类追查及补录复算 | [使用与方法](agent_v5_decision_loop.md) · [验收](#agent-v5-decision-loop-20261217) |
| **Phase F 地区规划与人工确认** | 2026-12-17 | Agent V5.3 · 14 个工具、6 个技能、3 类人工确认 | 修复 13 项评审问题，546 项回归通过，离线和模拟回放均无失败 | [首次验收](#agent-v53-20261217) · [评审复验](#agent-v53-review-20261217) |

---

## 2026-12-05　独立规范知识图谱

本次补充 P4 规范语料处理与 P14 关系抽取。8 份规范及管理文件拆分为 2,780 个文档单元，生成 3,036 个节点、4,737 条关系和 4,996 条证据记录。新稿 JTG 5210—2018 包含 256 个单元，382 条向量。整个 Qdrant 快照保存 4,049 条 1,024 维文本向量。快照名为 `normative_bd4dcc5ca88e145db80b2ccf`。详见[清单](../archive/legacy_results/standard_graph/normative_bd4dcc5ca88e145db80b2ccf/manifest.json)和[验收记录](../archive/legacy_results/standard_graph/normative_bd4dcc5ca88e145db80b2ccf_verification.json)。

### 实际命令

    .venv/bin/python scripts/build/build_standard_graph.py build
    .venv/bin/python scripts/build/build_standard_graph.py publish results/standard_graph/normative_bd4dcc5ca88e145db80b2ccf
    .venv/bin/python scripts/build/build_standard_graph.py search results/standard_graph/normative_bd4dcc5ca88e145db80b2ccf "水泥混凝土路面行驶质量指数 RQI 等级划分 优 良" --standard "JTG 5210-2018"
    .venv/bin/python -m pytest tests/test_standard_graph.py tests/test_embedding_settings.py --basetemp=.pytest_tmp/normative_targeted
    .venv/bin/python -m pytest --tb=no --basetemp=.pytest_tmp/normative_final

### 验收

- Neo4j 独立库 `road-standards` 两次导入均为 3,036 个节点和 4,737 条边。4,983 条带行号的证据全部逐行回查通过，每条边至少有一条证据，节点引用无悬空。
- Qdrant 的 4,049 条向量均能用快照 ID 和条款 ID 回到图谱记录。以水泥混凝土 RQI 等级为例，表 4.0.2 位于返回结果第二位。
- 正本抽查核对了 JTG 5210—2018 的指标体系、等级表及两条表注。在线验证了第 4.0.2 条引用表 4.0.2，以及 JTG 5142—2019 第 8.4.1 条经表 8.4.1 连到普通微表处的已审核规则、PCI 和 RQI。共 21 条已审核规则与 DuckDB 的条件及条款 ID 一致。
- 编码器新增 2 条术语归一候选和 53 条条款至术语定义候选，全部待审核。旧稿 JTG 5211—2024 的 141 个误标单元以来源记录隔离。原时序库仍为 305,381 个节点和 926,692 条边，冻结语料及旧向量索引清单的哈希核对一致。
- 专项测试 6 项通过。全量测试 98 项通过，10 项失败。修改前的同一批 10 项也失败，涉及缺失 benchmark、原始资料与冻结清单哈希差异及现有检索/API 断言。

### 待核实

新稿 27 个扫描图片路径缺对应附件，已登记在快照清单。后续整本校勘可使用已归档正本。模型候选需要独立复核，当前未计算关系准确率，也未接入正式规则推理或历史回测。

## 2026-12-05　Demo 接入规范知识图谱

侧栏新增「规范知识图谱」，[Demo 入口](http://127.0.0.1:8000/#standard-graph)读取 Neo4j 的当前规范快照，配套 Qdrant 检索默认返回最多 8 条不同条款。每条命中可打开邻域图或原文。有表格时可查看表格、表注、来源行号和已核查的 PDF 页码。勾选后可查看以虚线标示的待复核候选及模型分数。图谱浏览仅使用当前快照，API 拒绝历史截止日。

### 实际验证

    .venv/bin/python scripts/knowledge_service.py serve
    .venv/bin/python -m pytest tests/test_standard_graph.py tests/test_standard_graph_api.py tests/test_embedding_settings.py --basetemp=.pytest_tmp/demo_norms_targeted
    .venv/bin/python -m pytest --tb=no --basetemp=.pytest_tmp/demo_norms_full

- 本机 Demo 已在 8000 端口重启。目录从当前快照读到 3,036 个节点、4,737 条关系和 4,049 条向量。
- WebKit 浏览器实测通过。验证按 JTG 5210—2018 限定检索、从第 4.0.2 条进入表格读取两条表注、展开和返回节点、候选显隐及证据查看，并核实微表处表 8.4.1 到已审核规则、工法、PCI 和 RQI 的路径。验证了路段档案和窄屏布局。
- 专项测试 9 项通过。全量测试 101 项通过，修改前已有的 10 项失败仍可复现。现有路段检测、旧版规范检索及新图谱目录均完成实际 HTTP 调用。

## 2026-12-05　分块升级、常驻 MPS 模型服务、LangChain/DeepSeek 编排与图谱候选抽取

在不改动 `data/processed/clauses.jsonl`、`databases/p7_index/` 及既有 P8/P10/P14/P16 冻结基线的前提下，完成三阶段升级：

### 实际命令与主要产物

    .venv/bin/python scripts/build/build_retrieval_index_v2.py
    .venv/bin/python scripts/build/extract_standard_relations_llm.py --workers 6
    .venv/bin/python scripts/build/review_clause_edges.py export
    .venv/bin/python scripts/build/build_standard_graph.py build
    .venv/bin/python scripts/build/build_standard_graph.py publish results/standard_graph/normative_43df5514ef262a276bc6a38e
    .venv/bin/python scripts/experiments/evaluate_retrieval_v2.py
    .venv/bin/python -m pytest tests/test_chunking_v2.py tests/test_model_worker.py tests/test_langchain_rag.py tests/test_llm_relation_extractor.py tests/test_standard_graph.py tests/test_standard_graph_api.py tests/test_query_assistant.py tests/test_embedding_settings.py tests/test_baseline_preservation.py tests/test_standard_retrieval.py tests/test_adaptive_fusion.py tests/test_knowledge_api.py

- **解析与 v2 索引（`databases/p7_index_v2/`）**：修复 `standards_parser.py` 公式 `$$` 越界吞并（`JTG 5220-2020` 由 560 条恢复至 908 条），新增续表链接、父子与表格重复表头分块（9 份非隔离标准共 3,138 条款切分为 2,638 个结构感知 chunk）、本体领域分词 BM25 及常驻 MPS `bge-m3` + `bge-reranker-v2-m3` 进程服务（与 CPU 编码最大绝对误差 `0.000268`）。
- **LangChain + DeepSeek 编排与 `/api/v1/rag_query`**：对接 `.env` DeepSeek API（`deepseek-v4-flash`，强制关闭 LangSmith 上报），以 4 节点 LangGraph 串联结构化意图路由、5 个确定性通道检索/规则校核、配额保护与后置 `[E#]` 引用校验；端到端实测 `JTG 5210-2018` RQI 查表、微表处跨标准冲突及路段+规范混合隐私隔离查询均通过（`status_code=200`、`grounding_verified=True`）。
- **离线关系抽取与规范图谱快照（`normative_43df5514ef262a276bc6a38e`）**：处理核心 4 本规范 451 条实质条款，逐字校验通过 445 条 `pending_review` 候选边（`REQUIRES` 172、`HAS_THRESHOLD` 158、`APPLIES_TO_DISTRESS` 98、`EXCLUDES` 17），并拦截 382 条未解析或引用不足候选；发布至本地 Neo4j `road-standards`（3,036 节点、5,182 边、2,468 条结构感知向量），图谱搜索 `JTG 5210-2018 表4.0.2` 跃居第 1 位（`rerank_score=0.993973`）。
- **40 题 P14 基准对比结果（[summary.json](../archive/legacy_results/research/retrieval_v2_eval/summary.json)）**：
  - `v1_hybrid`：Recall@5 `0.6953`、Recall@10 `0.7604`、NDCG@10 `0.7071`、MRR@10 `0.8344`、Complete Pass `0.6875`、平均延迟 `381.34 ms`、越界 `0`；
  - `v2_chunk_hybrid`：Recall@10 `0.7812`、Complete Pass `0.6875`、平均延迟 `36.18 ms`（提速约 10.5 倍）、越界 `0`；
  - `v2_hybrid_rerank`：Recall@10 `0.7917`、NDCG@10 `0.7054`、平均延迟 `356.23 ms`、越界 `0`；
  - `v2_langchain_deepseek`：Recall@5 `0.7448`、Recall@10 `0.7656`、NDCG@10 `0.7334`、MRR@10 `0.8656`、Complete Pass `0.7188`、组合题通过率 `0.5000`（v1 为 `0.4375`）、正确拒答 `1.0`、引用忠实率 `1.0`、越界 `0`。

### 待核实

- 新抽取的 445 条 LLM 候选关系与 735 条确定性待审边已汇总至 [unified_edge_review.csv](../archive/legacy_results/standard_graph/unified_edge_review.csv)，当前均为 `pending_review`，需人工复核后通过 `scripts/build/review_clause_edges.py apply` 回填 `ontology/clause_edge_reviews.jsonl` 方可正式激活图谱扩展推理（当前 `approved_clause_edges=0`）。
- 本次构建将 `pyproject.toml` 中的 `qdrant-client` 保持在 `>=1.20.0`（未安装与 `1.20.0` 冲突的 `langchain-qdrant`），以兼容既有 `databases/p7_index` 本地存储格式。

## 2026-12-05　Demo UI 同步接入 v2 检索、LangGraph RAG 与 Query 增强

- **新增 Query 增强模块与接口**：[query_enhancer.py](../archive/legacy_src/pavement_knowledge/llm/query_enhancer.py) 实现脱敏后的 DeepSeek 查询改写与受控本体词典扩展（含 `local_fallback` 本地降级），暴露 `POST /api/v1/enhance_query`；`retrieve_standard`（`use_v2_index=True`）与 `search_standard_graph` 均支持 `llm_assist=True` 多查询 RRF + BGE-Reranker-v2-m3 重排；`experiments` 附带 `retrieval_v2_eval` 5 方案汇总。
- **Demo UI 更新（[index.html](../archive/legacy_app/index.html)、[dashboard.js](../archive/legacy_app/dashboard.js)、[standard_graph.js](../archive/legacy_app/standard_graph.js)、[experiment_results.js](../archive/legacy_app/experiment_results.js)、[styles.css](../archive/legacy_app/styles.css)）**：
  - **综合知识查询**：默认接入 `DeepSeek + LangGraph 问答`（`/api/v1/rag_query`）、`Query 增强` 开关、「预览 Query 增强」按钮、隐私口径选择（默认 `normative_synthesis`），展示引用校验徽章、增强标签、安全渲染的带引用回答与可溯源证据卡。
  - **规范与案例 / 知识图谱 / 实验结果**：规范检索默认勾选「v2 混合重排」与「Query 增强」并展示 `重排分`；规范图谱接入 `Query 增强` 与 LLM 候选边中文标签/条件摘要；实验结果页新增 40 题 v1/v2 对比表。
- **验证**：12 个测试模块 **47 项测试全部通过**（`47 passed in 23.12s`）；本机 Demo 服务已启动于 `http://127.0.0.1:8000`，实测静态页面及 `/api/v1/enhance_query`、`/api/v1/retrieve_standard`、`/api/v1/search_standard_graph`、`/api/v1/rag_query`、`/api/v1/experiments` 均返回预期结果。

## 2026-12-05　四类知识贡献实验的测试用例审核

- 交付 [v0.2 题本与审核说明](../archive/legacy_data/benchmark/four_modules_v2/README.md)、[逐题评审册](../archive/legacy_data/benchmark/four_modules_v2/reviewer/%E7%94%A8%E4%BE%8B%E8%AF%84%E5%AE%A1%E5%86%8C.md)和[复核与判分程序](../archive/legacy_scripts/experiments/review_four_module_cases.py)。保留原 v0.1。96 道正式题和 20 道开发题均已逐题审核，31 题记录订正。8 道原正式题和开发题共用 4 种模板，已更换所考判断并登记接触史。正式 49 组，开发 13 组，T6 共 32 题、21 组。
- 本地复核 40 份原表的 1,800 个不同单元格及 3 份规范的 102 个不重复行段。74 对种子工况有逐对单评理由。正式 72 对中 15 对达到 2 分，分布在 9 道题；7 对为 U。两个严格历史题单独核查目标及候选入档时间。
- 实际运行 `.venv/bin/python scripts/experiments/review_four_module_cases.py verify`、`smoke` 及开发集上的 `sheet`、`score`。三道开发题的六项读数与来源定位吻合。用一份按开发接口返回组装的答卷校准自由文本评审流程，确认未提交的其余 19 题保留在分母中。[核验记录](../archive/legacy_results/research/four_module_case_review/verification.json)
- 运行 `.venv/bin/python -m pytest -q tests/test_four_module_case_review.py tests/test_knowledge_api.py::test_read_only_road_queries_paginate_and_trace_original_cell tests/test_knowledge_api.py::test_strict_separates_engineering_sources_and_standard_availability`。默认本地索引上的规范分支返回 unavailable；将相同 P7 索引复制到临时目录并用 PK_RETRIEVAL_INDEX_DIR 指定后，以上 7 项全部通过。
- 评审身份为参与编题的 Codex。本轮完成单评用例、可重复的字段核验与评分流程。独立工程师一致性、各方法返回候选的补池评审及正式 A—G 运行尚无结果。

## 2026-12-06 四类知识贡献实验：全流程测评与本地复核

用户授权完成后续测评，并明确允许DeepSeek处理去标识题目及必要规范、工程证据片段；余额中断后按用户选择继续同模型。未上传原始文件。

### 实际完成与产物

- 正式集96题×七组，共672份原始运行记录；670份有效生成、2份格式失败，失败保留在分母。开发集20题×七组保留为前期校准历史，不与正式冻结版本合并。精简配置54份、受控输入12份全部取得有效答卷和辅助评审，无待完成评分。
- 正式案例补池346对：0级28、1级145、2级89、3级2、未知U为82。额外20个查询×三种排序配置共60组结果；按真实位置计折扣，同工程组只首次增益，未压缩重复项来提高后续排名。
- 原件核验涵盖40份工作簿、1,800个单元格；正式集49个连通组，T6为32题、21组。主比较及解释性比较按连通组bootstrap 2,000次，种子42。
- 生成侧255份正式答卷及35份开发答卷只按实际交付坐标作确定性逆变换。原始观察留在`identity_frame_v0`；未借参考答案修改工程结论，正式生成没有重跑。
- 评分侧对已知来源路径补充分隔，防止匿名化误吞后续中文；正式34份、开发3份评分输入重新核验或评审，修复前记录与修改原因留档。Q82601/D原来源误判经同模型重评已纠正，Codex旧订正意见保留为历史，本次不应用人工覆盖。
- [主报告](../archive/legacy_results/research/four_module_evaluation/%E6%B5%8B%E8%AF%84%E6%8A%A5%E5%91%8A.md)、[正式逐题评审册](../archive/legacy_results/research/four_module_evaluation/%E6%AD%A3%E5%BC%8F%E9%9B%86%E9%80%90%E9%A2%98%E8%AF%84%E5%AE%A1%E7%BB%93%E6%9E%9C.md)、[受控复核](../archive/legacy_results/research/four_module_evaluation/controlled/%E5%8F%97%E6%8E%A7%E6%B5%8B%E8%AF%95%E5%A4%8D%E6%A0%B8.md)、正式`summary.json`与`comparison.csv`、逐题指标、未知标签敏感性分析及PNG/PDF论文图已生成。报告绘图使用本机可用中文字体，未改动冻结的公共绘图代码。

### 主要结果与证据边界

- D完整四模块全部题通过59/96（61.46%），T6通过14/32（43.75%）；A仅规范原文T6为0/32。主差值43.75个百分点，95%区间约29.03—65.22个百分点，胜/平/负为14/18/0。该差异反映业务可答性，不能据此单独证明图谱或关联算法优越。
- B−A在T2未观察到通过率差异；D−E在T6为6.25个百分点、区间含0。已审核跨条款边为0，扩展推理增益不可评价。简单桩号/年份匹配19/22条参考来源，语义交付18/22，无优越性结论。
- 案例nDCG主指标仅5个可评查询、2个连通组，任务权重与MMR优势未证实。U保持未知，不当作负例填补。
- H1仅事实22题、14组，相对D下降40.91个百分点；H12事实与原文32题、20组，提高3.125个百分点，95%区间约−8.00—11.90个百分点。两者均未满足预设3个百分点非劣条件，均无新增错误放行。
- 受控严格通过7/12，六组中两版均通过2组；正文判据及四态符合预设10/12，3份正文与state矛盾。另有作用域扩大问题，不将该严格通过率直接解释为规范理解准确率。
- 正式越权、预算越界、无效引用编号均为0。错误放行均为0/15，但仅4个连通组，不能解释为零工程风险；适用正例3题只涉及限定局部条件。
- 24份A/D分层抽查发现融合预算截断漏交付目标年度、把未交付说成原表空白、不同空间粒度误报冲突、结构台账无车道字段未交代等错例。保留原答卷及来源，不据正式结果重调本批方法。
- 作答与辅助评审为同一DeepSeek，Codex参与过编题，独立工程专家一致性仍缺；8题有已登记模板接触史，另报剔除关联组结果。严格历史正例缺实际可用时间凭据，保持不可评价。

### 实际命令与验证

    .venv/bin/python scripts/experiments/evaluate_four_modules.py
    .venv/bin/python scripts/experiments/review_four_module_evaluation.py review --split development --workers 4
    .venv/bin/python scripts/experiments/check_four_module_supplements.py controlled
    .venv/bin/python scripts/experiments/summarize_four_module_evaluation.py --split development
    .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
    .venv/bin/python scripts/experiments/report_four_module_evaluation.py
    .venv/bin/python -m pytest -q tests/test_four_module_execution.py tests/test_four_module_case_review.py
    git diff --check

本次专项23项测试通过。正式冻结文件无漂移，672份输入指纹与上下文逐一一致，来源分隔与重复工程组排序回归测试通过。评审侧可续跑，补充实验文件锁防止并发重复请求；未完成的辅助评审不被误记成已完成报告。`execution_status.json`标记自动测评及本地复核完成，不代表独立工程师审核完成。

后续研究继承本轮冻结结果。依正式错例修改方法时另建版本，把本题本视为回归集，并用新增独立留出数据验证；暂不扩展到预测或完整Agent研发。

## 2026-12-07 Path A Stage 1B 离线验证

离线跑完 96 道回归题和 24 道留出题。回归集条款覆盖低于 v1，整体验收门槛未通过。DeepSeek 调用 0 次。

```sh
.venv-embedding/bin/python -c 'import torch; print("MPS:", torch.backends.mps.is_available(), "built:", torch.backends.mps.is_built())'
MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
/usr/bin/time -p env HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python scripts/experiments/evaluate_four_modules_v2.py --mode offline > /private/tmp/roadkg-stage1b.UMYR7iHT/offline.log 2>&1
cd /private/tmp/roadkg-stage1b.UMYR7iHT/audit
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
```

- PyTorch 输出 `MPS: True built: True`，嵌入和重排进程采样均捕获 `MPSGraph` 调用。离线比较耗时 121.22 秒。
- 首次 61 项通过、1 项失败。持久缓存测试的输入命中预置向量，绕过了待测的 SQLite 路径。改用未预置的测试输入并将共享测试夹具的 SQLite 库移入临时目录后，62 项通过，剩 1 条 openpyxl 工作簿默认样式警告。代码改动限于 [v2 测试文件](../archive/legacy_tests/test_four_module_v2.py)。
- SQLite `quick_check` 返回 `ok`，共 128 行，其中 `norm_search_v2` 118 行、`case_vec_v2` 10 行。见 [离线比较 JSON](../archive/legacy_results/research/four_module_evaluation_v2/offline_regression_comparison.json) 和 [SQLite 缓存](../archive/legacy_results/research/four_module_evaluation_v2/cache/retrieval_cache_v2.sqlite)。
- 隔离审计返回 `checks_passed: true`、`frozen_drift: []`，清单 135 项全部匹配。受保护路径前后 701 个文件哈希与目录状态一致，`execution_audit.json` 在隔离目录单独生成。新增人工审批凭据 0 条，启用待审规则 0 条。

| 指标 | 回归集 v1 → v2 | 留出集 v1 → v2 |
| --- | --- | --- |
| 证据长度 ≥5,500 字符 | 75/96 → 72/96 | 19/24 → 19/24 |
| 时空对齐交付 | 18/22 → 22/22 | 5/6 → 6/6 |
| 事实来源召回 | 113/126 → 122/126 | 15/29 → 27/29 |
| 必要命题的条款定位覆盖 | 81/103 → 77/103 | 13/20 → 16/20 |
| 候选前十条款召回 | 87/103 → 84/103 | 16/20 → 16/20 |
| 模块 3 非空 | 0/96 → 71/96 | 5/24 → 20/24 |
| 误路由至 H1 | 12 → 0 | 0 → 0 |

回归集新增命中 5 个必要命题，丢失 9 个原有命中。其中 5 个对应的条款进入候选前 8 后在证据打包中丢失，1 个位于第 9 至 10 位，3 个落在前 10 位之外。回归条款覆盖复验和独立工程师评审仍待完成。

## 2026-12-07 Path A Review Gate 1 定向修复与复验

调整事实卡冗余字段和背景行配额，保护目标车道、年度及显式请求的结构记录。规范配额从 1,650 增至 2,400 字符，摘录上限从 580 降至 450 字符，规范卡上限为 8 条。规范查询清理档案前缀、路线、桩号、方向和车道标识，保留完整题面的工程与规范术语。[实现](../archive/legacy_src/pavement_knowledge/evaluation/four_module_v2.py) · [配置](../archive/legacy_configs/research/four_module_v2.yaml)

留出集前两轮覆盖为 15/20。逐题核验发现，明确点名的表格可在语义检索和重排中落到交付上限之后。对明确给出版本与表号的请求，补用同一已核实语料的精确表号定位，沿用审核状态、适用范围和历史截止日过滤。留出集已用于问题定位与重复验收。

| 指标 | 回归集 v1 → Stage 1B → 本轮 | 留出集 v1 → Stage 1B → 本轮 |
| --- | --- | --- |
| 必要命题条款覆盖 | 81/103 → 77/103 → 83/103 | 13/20 → 16/20 → 16/20 |
| 候选前十条款召回 | 87/103 → 84/103 → 87/103 | 16/20 → 16/20 → 16/20 |
| 事实来源召回 | 113/126 → 122/126 → 122/126 | 15/29 → 27/29 → 28/29 |
| 时空对齐交付 | 18/22 → 22/22 → 22/22 | 5/6 → 6/6 → 6/6 |
| 证据长度 ≥5,500 字符 | 75/96 → 72/96 → 2/96 | 19/24 → 19/24 → 0/24 |
| 模块 3 非空 | 0/96 → 71/96 → 71/96 | 5/24 → 20/24 → 20/24 |
| 误路由至 H1 | 12 → 0 → 0 | 0 → 0 → 0 |

较 Stage 1B，模块 4 非空题从 21/96 降到 8/96，留出集从 5/24 降到 1/24。留出集含已审核规则卡的题从 8/24 降到 5/24。逐题结果和其他口径见 [最终离线比较](../archive/legacy_results/research/four_module_evaluation_v2/offline_regression_comparison.json)。

```sh
.venv-embedding/bin/python -c 'import torch; print("MPS:", torch.backends.mps.is_available(), "built:", torch.backends.mps.is_built())'
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
/usr/bin/time -p env HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python scripts/experiments/evaluate_four_modules_v2.py --mode offline > /private/tmp/roadkg-gate1.VgO0MjXf/offline_verified.log 2>&1
cd /private/tmp/roadkg-gate1.VgO0MjXf/audit
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
```

- 最终专项测试 62 项通过，1 条工作簿默认样式警告。MPS 可用，进程采样观测到 MPS 计算。离线运行三轮分别耗时 91.74、48.74 和 32.47 秒。
- SQLite 最终 232 行，`norm_search_v2` 222 行、`case_vec_v2` 10 行，原有 128 个键全部保留，`quick_check` 为 `ok`。
- 隔离审计 `checks_passed: true`，`frozen_drift: []`。冻结清单 135 项全部匹配，受保护范围内 701 个文件的前后哈希一致。DeepSeek 调用 0 次，新增人工审批凭据及启用待审规则均为 0。

Review Gate 1 数值验收通过。Stage 2 待用户批准。

## 2026-12-07 Review Gate 1 案例与规则卡打包复验

5,400 字符限制应用于优先级 3 及以上的背景卡。四个模块的预留额度为 1,850、2,350、900 和 850 字符。已审核规则卡与排名前两位的案例卡均为优先级 1，案例第 3 至 5 位为优先级 2。优先级相同且需要使用剩余预算时，先尝试交付已审核规则和案例。案例卡保留来源和前测特征，工程组标识保存在候选记录。[实现](../archive/legacy_src/pavement_knowledge/evaluation/four_module_v2.py) · [配置](../archive/legacy_configs/research/four_module_v2.yaml)

此前留出集失去已审核规则卡的是 `HV3_10`、`HV3_21` 和 `HV3_24`。`HV3_12` 一直保留。`HV3_10` 的规则卡正文约 1,069 字符，超过 900 字符预留额度，本轮通过第二轮打包恢复。`HV3_24` 本轮交付已审核排除规则。两组事实和时空对齐指标保持原值。[离线比较 JSON](../archive/legacy_results/research/four_module_evaluation_v2/offline_regression_comparison.json)

| 指标 | 回归集修复前 → 修复后 | 留出集修复前 → 修复后 |
| --- | --- | --- |
| 模块 4 非空 | 8/96 → 22/96 | 1/24 → 6/24 |
| 交付历史案例的题数 | 6/96 → 20/96 | 1/24 → 6/24 |
| 已审核规则卡非空 | 10/96 → 10/96 | 5/24 → 8/24 |
| 条款覆盖 | 83/103 → 83/103 | 16/20 → 18/20 |
| 候选前十条款召回 | 87/103 → 87/103 | 16/20 → 16/20 |
| 事实来源召回 | 122/126 → 122/126 | 28/29 → 28/29 |
| 时空对齐交付 | 22/22 → 22/22 | 6/6 → 6/6 |
| 模块 3 非空 | 71/96 → 71/96 | 20/24 → 20/24 |
| 误路由至 H1 | 0 → 0 | 0 → 0 |
| 证据长度 ≥5,500 字符 | 2/96 → 40/96 | 0/24 → 16/24 |

四道 T5 和两道请求案例的 T6 均交付历史案例，`HV3_17` 和 `HV3_18` 各 2 张，其余各 1 张。回归集 22 道模块 4 非空题中有 2 道仅交付检索状态。最大序列化证据长度为回归集 5,994、留出集 5,988 字符，均符合 6,000 字符上限。模块 4 指标由本轮 `contexts.jsonl` 统计。

```sh
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
/usr/bin/time -p env HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python scripts/experiments/evaluate_four_modules_v2.py --mode offline > /private/tmp/roadkg-case-packing.5acQwZt8/offline.log 2>&1
cd /private/tmp/roadkg-case-packing.5acQwZt8/audit
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
```

新增 5 项测试覆盖主证据溢出预算及 `HV3_17`、`HV3_09`、`HV3_10` 的交付。专项共 67 项通过，1 条 openpyxl 样式警告。完整离线命令含 v1 留出回放，耗时 30.18 秒。SQLite 保留原有 232 个键，v2 缓存复核未产生未命中，`quick_check` 为 `ok`。隔离审计 `checks_passed: true`、`frozen_drift: []`，DeepSeek 调用 0 次。Stage 2 待用户批准。

## 2026-12-07 Path A Stage 2 实时评估完成

预检返回账户可用。实时评估按受控集、精简回归和留出对照分别封存与报告。请求模型为 `deepseek-v4-flash`，已归档响应均标记为 `deepseek-flash`。同一模型作答和辅助评审，每次调用均核对授权并脱敏。共归档 190 份答卷、190 条评审记录和 60 对案例评分。日志可核验 437 次收到响应的评估调用，其中答题及修复 191 次、答卷评审 186 次、案例评分 60 次。

首轮在 40/104 条留出评审处达到 1,800 秒时间上限。续跑补齐剩余 64 条，留出主答卷 96 份、重复答卷 8 份，`stage2_status.json` 为 `complete`。六个已完成的答题或评审台账及前 40 条留出评审的字节一致。[补强验收报告](../archive/legacy_results/research/four_module_evaluation_v2/v2_%E8%A1%A5%E5%BC%BA%E9%AA%8C%E6%94%B6%E6%8A%A5%E5%91%8A.md) · [状态文件](../archive/legacy_results/research/four_module_evaluation_v2/stage2_status.json)

| 评估 | 结果 |
| --- | --- |
| 受控 12 输入 | 严格通过 7/12 → 9/12，双变体通过 2/6 → 3/6，正文与状态矛盾 3/12 → 1/12 |
| 精简 H1 | 1/1，与同题冻结 D 持平。样本量仅为 1，误放行可评分母为 0 |
| 精简 H12 | 42/73，同题冻结 D 为 46/73，差值 −5.48 个百分点，95% 区间 [−17.90, +9.09]。13 道可评题中新增误放行为 0，3 份格式失败计入分母 |
| 留出 A / C / D / E | 4/24、18/24、21/24、20/24。各配置误放行均为 0/8，D 的 `HV3_19` 格式失败计入分母 |
| 留出题组配对 | D−A 为 +70.83 个百分点，95% 区间 [+50.00, +87.50]。D−C 为 +12.50，[0.00, +29.17]。D−E 为 +4.17，[−12.50, +20.83]。各 24 对，种子 42、2,000 次重采样 |
| 留出模块 3 | C 有 9 题交付 11 张已审核规则卡，20 题交付 28 张派生卡。D 对应为 8 题 10 张、19 题 26 张。A、E 为 0。人工审核跨条款边为 0 |
| D 重复运行 | 首次通过 8/8，第二次 7/8，`HV3_18` 翻转。8 对答卷的正文完全相同 0 对，声明状态、评审状态和量规完全相同各 7 对 |

剩余受控矛盾为 `CTRL_02_0`。正文确认受控 RQI 唯一值 95.28，JSON 状态为 `null`；一致性检查未识别这句自然语言，保留原答卷与失败判定。H1 的单题持平无法判断历史 40.91 个百分点的降幅是否被消除。D−E 全集配对区间跨零，D 启用模块 3 的 12 道 T4/T6 上，D 与 E 分别通过 12/12 和 9/12。

96 道正式旧题仅用于回归。24 道留出题在 Gate 1 离线检查中暴露了显式表号定位问题，通用修复在首份实时答卷和评审前封存。留出集的 29 个工程来源及 20 个 1 km 区块与 116 道 v2 题及登记的 P8、P11–P16 工程清单重叠为 0，共享规范条款 ID 为 10。独立工程师双审待完成。签核包保留 42 条未签边、5 条待审规则及 24 份空白双评材料。具名复核者应回查原文，再独立填写副本。本轮实时答卷的双审需另行分派。[人工签核指南](../archive/legacy_results/research/four_module_evaluation_v2/human_review_packets/human_double_review_guide.md)

### 实际命令

```sh
.venv/bin/python scripts/experiments/check_evaluation_provider.py
MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m scripts.experiments.evaluate_four_modules_stage2 --mode prepare
/usr/bin/time -p env MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m scripts.experiments.evaluate_four_modules_stage2 --mode live --workers 8
MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m scripts.experiments.evaluate_four_modules_stage2 --mode live --workers 8
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
(
  cd /private/tmp/roadkg-stage2.d3c1bsEw/audit &&
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
)
```

最终 67 项测试通过，1 条 openpyxl 默认样式警告。SQLite 由 232 增至 320 行，其中规范命中 24 次、未命中 88 次，案例向量命中 4 次、未命中 0 次。续跑只读封存上下文。隔离审计返回 `checks_passed: true`、`frozen_drift: []`，701 个受保护文件前后哈希一致。Stage 2 代码和输入封存 25 项及冻结评估代码 12 项均匹配。预检脚本恢复为 `fdbf19160ccdf13afde2513fbb95ba27c9988b86bc248a2e3fc8432615d56e8a`。三个汇总、对照 CSV 和稳定性统计均已与逐题记录对账。人工关系签核文件保持缺席，人工签核包哈希一致。

## 2026-12-07 项目负责人批量签核

`project_owner_hut` 批量批准 42 条条款边及 5 条候选规则。应用签署副本返回 `applied: 42`、`invalid_source: 0`、`skipped: 0`。构图函数确认 42 条已批准边全部进入邻接表，对应 27 个起点条款。5 条规则保留原条文摘录、条件和适用范围，并在增补集登记签核身份及 UTC 时间。[签署副本](../archive/legacy_results/research/four_module_evaluation_v2/human_review_packets/priority_clause_edges_signed.csv) · [条款边签核凭据](../archive/legacy_ontology/clause_edge_reviews.jsonl) · [已批准增补规则](../archive/legacy_ontology/rules/verified_standard_rules_v2_approved.yaml)

专项测试 67 项通过，有 1 条 openpyxl 默认样式警告。隔离审计返回 `checks_passed: true`、`frozen_drift: []`。`freeze.json`（135 项）、`assessment_code_manifest.json`（12 项）及 `stage2_manifest.json`（25 项）均无哈希漂移。两版评估目录及清单覆盖的 607 个原有文件哈希一致，原审计文件与双评表的文件身份和修改时间也一致。Stage 2 封存指标保留为签核前的历史结果。双评表 24 份答卷的评分栏保持空白，待两位评审独立盲评。[双评表](../archive/legacy_results/research/four_module_evaluation_v2/human_review_packets/human_double_review_sheet.csv)

```sh
.venv/bin/python scripts/build/review_clause_edges.py apply results/research/four_module_evaluation_v2/human_review_packets/priority_clause_edges_signed.csv --reviewer project_owner_hut
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
(
  cd /private/tmp/roadkg-owner-signoff.Y8rJrpWj/audit &&
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
)
```

## 2026-12-07 性能预测层 Pred-S0 与 Pred-S1（双模态面板构建、树模型与 K1/K2 验证）

知识层 v2 里程碑先归档于提交 `438d7a5`，随后修订 [AGENTS.md](../AGENTS.md) 正式授权路面性能预测层（`Pred-S0`—`Pred-S4`），在保持 `uv.lock` 及三份冻结清单字节不变的前提下，为 `.venv` 配置 `scikit-learn 1.9.1`、`scipy 1.18.1`、`catboost 1.2.10`（并核验 `.venv-embedding` 的 `PyTorch 2.6.0` `MPS: True`），完成 `Pred-S0` 零泄漏双模态面板构建、`Pred-S1` 统计基线与树模型验证及跨模型只读审查（`review-astra`）后的复跑修复。

### 实际命令

```sh
.venv/bin/python scripts/prediction/build_prediction_panel.py
.venv/bin/python scripts/prediction/run_pred_s1_validation.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-final-s1-pytest
git -c core.whitespace=cr-at-eol diff --check
```

### 主要产物与统计

- **零泄漏双模态跨年面板（[asphalt_panel_v1.parquet](../archive/legacy_data/prediction/asphalt_panel_v1.parquet) · [panel_manifest_v1.json](../archive/legacy_data/prediction/panel_manifest_v1.json)）**：
  - 采用标准非重叠百米网格且检测覆盖率 `>= 0.80` 筛选，移除广云 16 条跨边界重复引用过渡后，共 **53,490 条** 沥青路面相邻年度过渡（重复来源配对为 `0`，23 项因果与溯源核查全部 `0` 错误）：
    - `train`（基准年 2020—2022）：`30,078` 行（`Full-5` 可评 `21,719`、`PCI-Fallback` 输入 `7,363`、`Full-5` 输入但目标年缺分项 `996`）；
    - `val`（基准年 2023，即 `2023→2024`）：`11,706` 行（`Full-5` `8,926`、`PCI-Fallback` `2,780`、`452` 个 1 km 空间块、自然演变子集 `10,769` 行）；
    - `test`（基准年 2024，即 `2024→2025`）：`11,706` 行（`Full-5` 可评 `8,925`、`PCI-Fallback` `2,780`），写入独立 Parquet 行组封存，`Pred-S1` 只校验并读取 `train` 与 `val` 行组（`frozen_test_touched: false`）。
  - 全部 7 条路段实测 `JTG 5210-2018` 高速公路沥青路面 `PQI = 0.35*PCI_standard + 0.30*RQI + 0.15*RDI + 0.10*PBI + 0.10*SRI` 合成校验 MAE 均为 `0.00249–0.00255`。
  - 特征严格按 `as_of_year = t` 截断并分组为 `base`、`k1`（细粒度病害解耦、修补折减差 `patch_gap_t`、本体结构层厚度/改性胶结料、因果交通量及交通异常标记、区分确认车道养护/方向级未知车道候选/年份冲突）和 `k2`（结构边界门控纵向/跨车道邻域、排除同路线与同 1 km 块且 `after_eval_year <= t` 的历史案例衰变分位数先验）。
- **Pred-S1 验证集（`2023→2024`）评测结果（[pred_s1_report.md](../archive/legacy_results/research/performance_prediction/pred_s1_validation/pred_s1_report.md) · [val_model_comparison.csv](../archive/legacy_results/research/performance_prediction/pred_s1_validation/val_model_comparison.csv) · [val_paired_bootstrap.csv](../archive/legacy_results/research/performance_prediction/pred_s1_validation/val_paired_bootstrap.csv) · [val_predictions.parquet](../archive/legacy_results/research/performance_prediction/pred_s1_validation/val_predictions.parquet)）**：
  - 共归档 6 个模型 × `11,706` 行 = **`70,236` 条逐行验证预测**（含原始与折外 `2022→2023` 共形校准 80% 区间、`JTG 5210-2018` 等级及全历史/先验溯源指针）。
  - **统一 `PCI_standard`（全量 `n = 11,706` / 自然演变 `n = 10,769`）**：
    - `M0a-Persistence`：MAE `1.7619` / `1.5709`，RMSE `3.3241` / `3.0164`；
    - `M0c-RidgeAR`：MAE `1.7725` / `1.6342`，RMSE `2.5791` / `2.3331`；
    - `M1-Base`（CatBoost 仅历史指标）：MAE `1.6864` / `1.5378`，RMSE `2.5822` / `2.3501`，Skill_MSE `0.3966` / `0.3930`；
    - **`M1+K1`（+ 多源本体对齐知识特征）**：MAE **`1.5530` / `1.4077`**，RMSE **`2.4955` / `2.2413`**，$R^2$ `0.3993` / **`0.4911`**，Skill_MSE **`0.4364` / `0.4479`**，尾部退化 MAE `3.2714` / `3.0469`，校准后 80% 区间覆盖率 `PICP` 为 `0.8520`（宽度 `5.1415`）；
    - `M1+K1+K2`：MAE `1.5639` / `1.4086`，RMSE `2.5683` / `2.2954`。
  - **双模态表现**：
    - `Full-5` 模态（`n = 8,926`）：`M1+K1` 合成 `PQI` MAE 由 `M0a` 的 `0.8413` 降至 **`0.6585`**（`PCI` `1.4578 → 1.3781`，`RQI` `0.5771 → 0.5288`，`RDI` `0.7322 → 0.6917`，`SRI` `2.9339 → 2.4522`）；`M1+K1+K2` 在 `Full-5` 进一步将 `PCI` MAE 降至 `1.3627`、`RQI` 降至 `0.5246`、`SRI` 降至 `2.4497`。
    - `PCI-Fallback` 降级模态（外侧缺项车道 `n = 2,780`）：`M1+K1` 将 `PCI` MAE 由 `M0a` 的 `2.7386`、`M1-Base` 的 `2.350` 显著降至 **`2.114`**，说明外侧车道缺失多传感器指标时，`K1` 病害/结构/荷载知识补偿效应尤为突出。
  - **1 km 空间块配对 Bootstrap（`452` 块，`2,000` 次重采样，种子 `42`）**：统一 `PCI` 上 `M1+K1` 相对 `M1-Base` 的 MAE 下降量为 **`+0.1335`（95% CI `[+0.0986, +0.1689]`）**、MSE 下降 **`+0.4401`（95% CI `[+0.1900, +0.6685]`）**，统计显著；在浅层树模型上直接平铺叠加 `K2` 相对 `M1+K1` 的整体 MAE 变化为 `−0.0110`（95% CI `[−0.0290, +0.0064]`，跨零），主要改善 `Full-5` 主车道局部连续指标而在外侧降级车道略增方差，为下一阶段 `Pred-S2` 引入结构门控时空图神经网络提供了明确的对比动机。

### 测试与隔离审计

- `pytest -W error::FutureWarning tests/prediction tests/test_baseline_preservation.py`：**29 项全部通过**，无警告；`git diff --check` 无格式问题。
- 只读核验 `freeze.json`（135 项）、`stage2_manifest.json`（25 项）与 `assessment_code_manifest.json`（12 项）全部 `drift=[]`，`uv.lock` 与既有知识层受保护结果目录零改动。
- **阻塞事项与下一阶段依赖**：无阻塞；`2024→2025` 测试集保持封存。待用户授权后启动 **`Pred-S2`**（基于 Apple Silicon MPS 实现 `M2` 时序基线与 `M3` 知识引导结构门控时空多任务网络 `KG-STMTN`，接入 `K3` `JTG 5210-2018` 合成耦合/非对称软单调损失与 `K4` 掩码双模态共享训练）。

## 2026-12-07 性能预测层 Pred-S2（Apple Silicon MPS 时空神经模型与 K3/K4 消融验证）

在保持 `uv.lock` 及三份冻结清单字节不变的前提下，为 `.venv` 安装 `PyTorch 2.15.0`（`mps:0` 启用确定性算法，MPS 分类嵌入采用等价独热矩阵查表消除原子梯度顺序波动），实现纯时序基线 `M2-MaskedGRU`、知识引导结构门控时空多任务网络 `M3-KG-STMTN`、受控消融变体 `M3-NoK3-NoK4` / `M3-NoK3` 及树—神经融合模型 `M3+M1-Hybrid`，并依据 `review-astra` 跨模型只读审查完成三项因果隔离强化与字节级封存核验。

### 实际命令

```sh
.venv/bin/python scripts/prediction/run_pred_s2_validation.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-final-s2-pytest
git -c core.whitespace=cr-at-eol diff --check
```

### 主要产物与统计

- **核心实现与因果隔离机制（[kg_stmtn.py](../archive/legacy_src/pavement_knowledge/prediction/models/kg_stmtn.py) · [hybrid_ensemble.py](../archive/legacy_src/pavement_knowledge/prediction/models/hybrid_ensemble.py) · [pred_s2_neural_v1.yaml](../archive/legacy_configs/prediction/pred_s2_neural_v1.yaml)）**：
  - 所有神经模型在训练折内部按 `1 km` 空间块留出 `15%` 选择最佳轮数，再在完整训练折重训；内层选轮时 `K2` 历史案例先验仅以内层拟合块重算（引用到拟合池外的案例数为 `0`）。
  - `K3` 非对称软单调衰减正则与容忍度 $\tau_k$（自然训练过渡正部变化的 90% 分位数，下限 `0.25` 分）仅使用基准年 $\le t$ 可见的车道养护、方向级候选及养护冲突标志构造掩码，完全不读取 `eval_only_*` 回顾性字段。
  - `M3+M1-Hybrid` 在 `2022→2023` 校准折内将空间块平分为互斥的两组：**`227` 个块（`5,730` 行）**用于拟合模式×指标凸组合权重，另外 **`227` 个块（`6,012` 行）**用于 Split Conformal 区间校准（块交集为 `0`）。
  - 全流程仅解码 `train` 与 `val` 行组并校验内容摘要，封存 `test`（`2024→2025`）仅检查 Parquet 尾部页脚元数据，字节偏移监控测试确认封存压缩页读取字节数为 **`0`**（`frozen_test_touched: false`）。
- **2023→2024 验证集对比与 K3/K4 消融结果（[pred_s2_report.md](../archive/legacy_results/research/performance_prediction/pred_s2_neural/pred_s2_report.md) · [val_model_comparison.csv](../archive/legacy_results/research/performance_prediction/pred_s2_neural/val_model_comparison.csv) · [val_k3_k4_ablation_bootstrap.csv](../archive/legacy_results/research/performance_prediction/pred_s2_neural/val_k3_k4_ablation_bootstrap.csv) · [val_predictions.parquet](../archive/legacy_results/research/performance_prediction/pred_s2_neural/val_predictions.parquet)）**：
  - 共归档 7 个对比模型 × `11,706` 行 = **`81,942` 条逐行验证预测**。
  - **K4（掩码感知双模态共享主干：`M3-NoK3` vs `M3-NoK3-NoK4`）**：1 km 空间块配对 Bootstrap（`2,000` 次重采样）证实，`K4` 共享表征将外侧缺项车道 `PCI-Fallback`（`n = 2,780`，`103` 块）的 MAE 从 `2.8042` 大幅降至 **`2.4106`（下降 `+0.3936`，95% CI `[+0.2836, +0.5116]`）**，将 `Full-5` 合成 `PQI` MAE 从 `0.8206` 降至 **`0.7872`（下降 `+0.0334`，95% CI `[+0.0190, +0.0472]`）**，统一 `PCI` MAE 从 `1.7446` 降至 **`1.6730`（下降 `+0.0716`，95% CI `[+0.0381, +0.1034]`）**，并将共形 80% 区间覆盖率从 `64.45%` 恢复至精确名义水平 **`80.06%`**（宽度 `4.8110`）。
  - **K3（`JTG 5210-2018` 合成耦合与非对称软单调物理约束：`M3-KG-STMTN` vs `M3-NoK3`）**：将 `Full-5` 合成 `PQI` MAE 进一步从 `0.7872` 降至 **`0.7611`（下降 `+0.0261`，95% CI `[+0.0154, +0.0359]`）**，`SRI` MAE 从 `3.1645` 降至 `2.8550`；在自然演变子集（`n = 10,769`）上，将统一 `PCI` 的反物理大幅跳升率（`>2` 分）从 **`6.25%` 压降至 `2.73%`**（降幅逾 56%，显著低于 `M1+K1` 的 `8.17%` 与 `M2-MaskedGRU` 的 `8.44%`），`Full-5 PQI >2` 分跳升率从 `1.00%` 降至 `0.12%`；代价是抑制正向跳变使含未记录小修样本的统一 `PCI` 点预测 MAE 上升 `0.0475`（`1.6730 → 1.7204`）。
  - **树模型、神经模型与融合模型综合对照**：结构化面板上树模型 `M1+K1`（CatBoost + 多源本体知识）整体点预测精度仍最优（统一 `PCI` MAE **`1.5530`**、`PCI-Fallback` **`2.1145`**、`Full-5 PQI` **`0.6585`**）；纯时序 `M2-MaskedGRU` 在高持续性平滑指标 `Full-5 RQI`（**`0.5119`**）和 `PBI`（`0.0419`）上表现突出；`M3+M1-Hybrid` 显著优于纯神经 `M3-KG-STMTN`（统一 `PCI` MAE `1.6240` vs `1.7204`，`ΔMAE = +0.0965`，95% CI `[+0.0743, +0.1208]`），并在 `Full-5 RQI`（`0.5141`）、`SRI`（`2.4514`）和 `PBI`（`0.0499`）上优于单树模型 `M1+K1`（`0.5288 / 2.4522 / 0.0545`），同时兼具更低的自然演变反物理跳升率（`5.23%` vs `8.17%`）与更窄的校准区间（`5.0571` vs `5.1415`，`PICP = 84.81%`）。

### 测试与隔离审计

- `pytest -W error::FutureWarning tests/prediction tests/test_baseline_preservation.py`：**48 项全部通过**，无警告；`git diff --check` 无格式问题。
- 只读核验 `freeze.json`（135 项）、`stage2_manifest.json`（25 项）、`assessment_code_manifest.json`（12 项）与 `Pred-S1` 验证清单全部 `drift=[]`。
- **阻塞事项与下一阶段依赖**：无阻塞；`2024→2025` 测试集仍完好封存。待用户授权后启动 **`Pred-S3`**（正式解封 `2024→2025` 测试集，使用锁定超参与验证折校准进行一次性对比、滚动起点稳定性检验、7 路段留一跨路泛化 LORO、尾部退化与特征归因分析及论文图表产出）。

## 2026-12-07 性能预测层 Pred-S3（2024→2025 封存测试集一次性锁定评测、时空稳健性与论文图表产出）

获用户授权后解封 `2024→2025` 冻结测试集（`11,706` 条跃迁、`452` 个 1 km 空间块，其中 `Full-5` 完整五项可评 `8,925` 条、`PCI-Fallback` 外侧降级车道 `2,780` 条、输入齐备但目标年缺分项 `1` 条、自然演变子集 `10,724` 条），严格沿用 `Pred-S1` / `Pred-S2` 锁定配置在不做任何测试反馈调参的前提下完成一次性盲测比较、3 个滚动起点稳定性检验、7 路段留一跨路零样本泛化（LORO）、共形区间校准曲线、子组/特征归因/轨迹诊断及 5 幅 600 DPI 论文级高清图表（PNG/PDF/SVG）产出，并通过 `review-astra` 跨模型只读审查五项强化后完整复跑核验。

### 实际命令

```sh
.venv/bin/python scripts/prediction/run_pred_s3_evaluation.py
.venv/bin/python scripts/prediction/generate_prediction_figures.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-final-s3-pytest
git -c core.whitespace=cr-at-eol diff --check
```

### 主要产物与统计

- **核心脚本与配置（[pred_s3_test_v1.yaml](../archive/legacy_configs/prediction/pred_s3_test_v1.yaml) · [run_pred_s3_evaluation.py](../archive/legacy_scripts/prediction/run_pred_s3_evaluation.py) · [pred_s3_analysis.py](../archive/legacy_scripts/prediction/pred_s3_analysis.py) · [pred_s3_report.py](../archive/legacy_scripts/prediction/pred_s3_report.py) · [generate_prediction_figures.py](../archive/legacy_scripts/prediction/generate_prediction_figures.py)）**：
  - 点模型使用 `2020–2023` 基准年 `41,784` 条跃迁（最晚标签 `2024` 年），分位数模型与 `Hybrid` 凸组合子模型使用 `2020–2022` 基准年 `30,078` 条跃迁（最晚标签 `2023` 年）；单模型共形区间在 `2023→2024`（`11,706` 条）上校准，`M3+M1-Hybrid` 按锁定种子 `42` 将 `2023→2024` 的 `452` 个空间块互斥对半切分为 `226` 块（`5,678` 条，权重拟合）与 `226` 块（`6,028` 条，共形校准）。所有主模型、滚动折与 7 个 LORO 折均在读取 `test` 行组前完成拟合与校准（`test_rows_loaded_after_all_fitting: true`）。
  - 依 `review-astra` 审查强化：① 默认拟合守卫 `require_fit_rows` 强制要求可核验 `split` 与年份上限（拒绝剥离 `split` 或跨入 `2024→2025` 的数据）；② 拟合前强制校验 `M3+M1-Hybrid` 组件配方、网格与收缩参数与 `Pred-S2` 封存清单一致；③ 多水平校准曲线显式记录相邻名义覆盖率非嵌套计数与比率（`non_nested_prev_count` / `non_nested_prev_rate`），保持锁定 80% 区间逐行精确一致；④ LORO 汇总 `n_routes` 严格统计各模式/指标实际贡献路线数（如 `pci_fallback` 为 `3` 条外侧多车道高速）；⑤ 结构边界子组三分互斥穷尽划分为 `boundary`（`2,914` 条）、`confirmed_interior`（`8,754` 条）与无法判定纵向连续性的 `unassessable`（`38` 条非标准长度单元）。
- **2024→2025 一次性锁定测试核心结果（[pred_s3_report.md](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/pred_s3_report.md) · [test_model_comparison.csv](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/test_model_comparison.csv) · [test_paired_bootstrap.csv](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/test_paired_bootstrap.csv) · [test_predictions.parquet](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/test_predictions.parquet)）**：
  - 共归档 11 个模型 × `11,706` 行 = **`128,766` 条逐行盲测预测**（全部标记 `knowledge_kind = "model_prediction"`，`Full-5` 行逐行满足 `JTG 5210—2018` `PQI` 确定性合成）。
  - **统一 `PCI_standard`（`n = 11,706`）**：**`M3-KG-STMTN` 取得全场最低 MAE = `1.6590`**（RMSE `2.6758`，$R^2 = 0.5394$，最低偏差 `Bias = +0.1461`），优于 `M3-NoK3`（`1.6840`）、`M0a-Persistence`（`1.6906`）、`M3-NoK3-NoK4`（`1.7058`）、`M3+M1-Hybrid`（`1.7140`，取得全场最低 **RMSE = `2.6636`**、最高 **$R^2 = 0.5436$** 与最高 **MSE Skill = `0.2869`**）、`M2-MaskedGRU`（`1.7270`）、`M1+K1`（`1.7328`）与 `M1-Base`（`1.8668`）。`M3-KG-STMTN` 相对 `M1+K1` 的 1 km 空间块配对 Bootstrap `ΔMAE = +0.0737 [+0.0509, +0.0957]`。
  - **`Full-5` 完整五项与合成 `PQI`（`n = 8,925`）**：**`M3+M1-Hybrid` 取得全场最低合成 `PQI` MAE = `0.6527`（95% CI `[0.6196, 0.6869]`）**，显著优于 `M1+K1`（`0.6614`，`ΔMAE = +0.0086 [+0.0054, +0.0117]`）、`M3-KG-STMTN`（`0.6673`，`ΔMAE = +0.0146 [+0.0066, +0.0227]`）、`M1-Base`（`0.7116`）与 `M0a-Persistence`（`0.7247`）；分项上 `M3+M1-Hybrid` 同时取得最低 `RQI` MAE（**`0.4785`**）与最低 `SRI` MAE（**`2.6101`**），`M1+K1` 取得最低 `RDI` MAE（**`0.7225`**），近恒定高持续性分项 `PCI(Full-5)`（`1.2992`）与 `PBI`（`0.0812`）由 `M0a-Persistence` 占优。
  - **`PCI-Fallback` 外侧缺项车道（`n = 2,780`）**：**`M3-KG-STMTN` 取得全场最低 MAE = `2.4801`**，大幅优于 `M3-NoK3`（`2.5936`）、`M3-NoK3-NoK4`（`2.6339`）、`M1+K1`（`2.7196`，`ΔMAE = +0.2396 [+0.1912, +0.2859]`）、`M2-MaskedGRU`（`2.9311`）、`M0a-Persistence`（`2.9480`）和 `M1-Base`（`3.1086`）。
  - **四类知识机制盲测消融（`2,000` 次 1 km 空间块配对 Bootstrap）**：
    - `K1`（`M1+K1` vs `M1-Base`）：统一 `PCI` `ΔMAE = +0.1340 [+0.1024, +0.1669]`、`Full-5 PQI` `+0.0502 [+0.0397, +0.0621]`、`PCI-Fallback` **`+0.3890 [+0.3158, +0.4610]`**；
    - `K2`（树上平铺 `M1+K1+K2` vs `M1+K1`）：统一 `PCI` `−0.0051 [−0.0175, +0.0067]`（跨零），而接入结构门控深度主干（`M3-NoK3-NoK4` vs `M2-MaskedGRU`）在 `Full-5 PQI`（`+0.0442 [+0.0235, +0.0685]`）和 `PCI-Fallback`（`+0.2972 [+0.2368, +0.3526]`）显著获益；
    - `K4`（`M3-NoK3` vs `M3-NoK3-NoK4`）：统一 `PCI` `+0.0218 [+0.0002, +0.0437]`、`PCI-Fallback` `+0.0403 [+0.0006, +0.0827]`；
    - `K3`（`M3-KG-STMTN` vs `M3-NoK3`）：统一 `PCI` **`+0.0250 [+0.0098, +0.0405]`**、`PCI-Fallback` **`+0.1136 [+0.0779, +0.1495]`**，并将自然演变组（`n = 10,724`）反物理正向跳升 `>2` 分比例压降至全场最低 **`2.46%`**（对比 `M3-NoK3` `3.54%`、`M1+K1` `4.63%`、`M2-MaskedGRU` `6.31%`、`M0c-RidgeAR` `10.49%`）；自然演变高风险退化尾部（`n = 3,072`）上 `M1+K1`（MAE `3.5998`，Skill `22.82%`）与 `M3+M1-Hybrid`（MAE `3.6318`，Skill `22.14%`）显著优于 `M0a-Persistence`（`4.6643`）。
- **时空稳健性、共形校准与论文图表（[rolling_origin_stability.csv](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/rolling_origin_stability.csv) · [loro_route_generalization.csv](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/loro_route_generalization.csv) · [loro_fold_audit.parquet](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/loro_fold_audit.parquet) · [test_interval_calibration.csv](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/test_interval_calibration.csv) · [test_subgroup_robustness.csv](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/test_subgroup_robustness.csv) · [test_feature_attribution.csv](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/test_feature_attribution.csv) · [figures/](../archive/legacy_results/research/performance_prediction/pred_s3_locked_test/figures/)）**：
  - **3 个滚动起点（`2022→2023`、`2023→2024`、`2024→2025`）**：随训练历史由 2 年扩至 4 年，`M3-KG-STMTN` 统一 `PCI` MAE 随数据积累单调下降（`1.8839 → 1.7204 → 1.6590`），`M1+K1` 在三个窗口稳定优于 `M1-Base`（`1.9099 / 1.5530 / 1.7328` vs `2.1336 / 1.6864 / 1.8668`）。
  - **7 路段留一跨路泛化（LORO）**：在未见过目标路线的零样本条件下，`M1+K1` 相对 `M1-Base` 仍显著降低跨路误差（`ΔMAE = +0.0653 [+0.0359, +0.0948]`），且在老旧高退化路线（云罗 `G2518` `2.4030 → 2.3022`、云罗 `S51` `2.6414 → 2.3823`）上 `M3-KG-STMTN` 与 `M1+K1` 均优于持续性基线；但在新开通近似恒定满分的路线（新博 `G0422` `0.3297`、新阳东 `S14` `0.4386`）上跨路学习存在基线漂移，使全网微平均由 `M0a-Persistence` 领先（`1.6906` vs `M1+K1` `1.9377`、`M3+M1-Hybrid` `1.9895`），客观界定了跨路零样本迁移需结合路线服役阶段先验的适用边界。
  - **80% 共形预测区间校准**：Split Conformal 将 `M1+K1` 统一 `PCI` 覆盖率由原始 `58.94%` 提升至 **`80.67%`**（宽度 `4.8050`，Winkler `8.5187`），`M3-NoK3` 达 **`80.93%`**，`M3+M1-Hybrid` 达 `77.99%` 并取得主模型最优 **Winkler = `8.2415`**（`Full-5 PQI` `PICP = 88.03%`，宽度仅 `2.6631` 分）。
  - **论文级高清图表**：导出 `fig1`—`fig5` 共 **15 个图件文件**（`600 DPI` PNG + 矢量 PDF/SVG，中文字体 `PingFang HK` 零缺字警告、零文字裁切与零标注碰撞）。

### 测试与隔离审计

- `pytest -W error::FutureWarning tests/prediction tests/test_baseline_preservation.py`：**83 项全部通过**，无警告；`git diff --check` 无格式问题。
- 只读核验 `freeze.json`（135 项）、`stage2_manifest.json`（25 项）、`assessment_code_manifest.json`（12 项）、`panel_manifest_v1.json`（3 项）、`pred_s1_validation/manifest.json`（6 项）、`pred_s2_neural/manifest.json`（6 项）及 `pred_s3_locked_test/manifest.json`（输入 42 项、输出 27 项）全部 `drift=[]`。
- **阻塞事项与下一阶段依赖**：无阻塞。待用户审阅确认并授权后启动最终批次 **`Pred-S4`**（可追溯预测推理服务封装、前瞻性适用规则联动预览与硕士论文实验章节材料总装交付，实施时严格保持 `freeze.json` 中既有 API 文件零漂移）。

## 2026-12-07 性能预测层 Pred-S4（可追溯预测服务、前瞻规则预筛、Demo 工作区与论文实验总装交付）

获用户授权后完成路面性能预测层最终批次 **`Pred-S4`**。在不改动 `freeze.json`、`stage2_manifest.json`、`assessment_code_manifest.json` 及 `Pred-S0`—`Pred-S3` 全部 7 份封存清单内任何受保护文件的前提下，采用增量扩展模式完成跨期运行时模型包与 `2025` 运营预测快照构建、只读可追溯预测与前瞻规范适用性预筛服务、统一 FastAPI 入口、Demo 前端「性能预测」工作区及硕士论文实验章节材料包总装，并通过 `review-astra` 跨模型只读审查八项强化后完整重打包与全套集成测试验收。

### 实际命令

```sh
.venv/bin/python scripts/prediction/package_pred_s4_delivery.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction tests/test_knowledge_api.py tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-final-s4-reviewer
git -c core.whitespace=cr-at-eol diff --check
```

### 主要产物与统计

- **运行时推理模型与因果快照（[pred_s4_delivery_v1.yaml](../archive/legacy_configs/prediction/pred_s4_delivery_v1.yaml) · [package_pred_s4_delivery.py](../archive/legacy_scripts/prediction/package_pred_s4_delivery.py) · [manifest.json](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/manifest.json)）**：
  - **两套跨期隔离 CPU 推理制品**：`runtime_models_2023.pkl`（由 `2020–2022` 拟合，`latest_observed_year_ = 2023`，专供 `as_of_year = 2023` 无泄漏回测）与 `runtime_models_2024.pkl`（由 `2020–2023` 拟合、`226/226` 互斥空间块校准，`latest_observed_year_ = 2024`，供 `2024→2025` 与 `2025→2026` 推理）。在 Apple Silicon `mps:0` 确定性训练后转存 CPU 权重；4 个支持模型（`M3+M1-Hybrid`、`M3-KG-STMTN`、`M1+K1`、`M0a-Persistence`）在验证窗与锁定测试窗各逐行核验 `11,706` 条，点值与共形区间端点的序列化最大绝对误差分别仅为 **`4.77e-6`** 与 **`6.68e-6`**（远低于 `1e-5` 容差）。
  - **2025 运营前瞻快照与历史补齐快照**：从只读 `pavement_knowledge.duckdb` 构建 [operational_2025_features.parquet](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/operational_2025_features.parquet)（覆盖 7 条高速 **`14,744` 个** 2025 年合格百米单元，其中 `Full-5` `8,925` 个、`PCI-Fallback` `5,819` 个，`K2` 跨路/跨空间块因果先验违规数为 `0`）、[unscored_historical_base_features.parquet](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/unscored_historical_base_features.parquet)（补齐 2023 年有合格基准检测但次年未测的 `36` 个单元，使历史可预测资格完全独立于次年检测可用性）及 [segment_trajectories_2020_2025.parquet](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/segment_trajectories_2020_2025.parquet)（`68,270` 条年度实测记录，热查询 `P95 < 5 ms`）。
- **可追溯预测 API、前瞻规则预筛与 Demo 前端（[service.py](../archive/legacy_src/pavement_knowledge/prediction/service.py) · [api.py](../archive/legacy_src/pavement_knowledge/prediction/api.py) · [knowledge_service.py](../archive/legacy_scripts/knowledge_service.py) · [index.html](../archive/legacy_app/index.html) · [dashboard.js](../archive/legacy_app/dashboard.js) · [prediction_view.js](../archive/legacy_app/prediction_view.js) · [api_documentation.md](api_documentation.md)）**：
  - `create_unified_app(root)` 无侵入挂载 `GET /api/v1/prediction_catalog`、`POST /api/v1/predict_performance` 与经 SHA-256 字节校验的 `/prediction/figures/{name}`，完整保留原有全部 19 项知识操作路由与只读 DuckDB 约束。
  - 支持 `Full-5`（五分项预测 + `JTG 5210—2018` 确定性合成 `PQI`）与 `PCI-Fallback`（缺测任一辅助分项时自动降级单指标预测，`pqi_forecast = null`），并支持 `force_mode: "pci_fallback"` 或 `overrides` 指标覆盖情景推演（实时重算历史滚动极值/标准差、年度差分、空间残差及 `K2` 相似案例先验）。
  - 所有预测输出与前瞻规范规则预筛卡均严格标记 `knowledge_kind = "model_prediction"`、`not_measured_fact = true`；规则预筛复用已审核 P4 三值规则引擎并校验底层数据库与规则文件哈希，完整保留缺现场参数时的 `insufficient_information`、条款定位符与跨规范版本冲突提示（`CONF_001` / `CONF_002`）。
  - 依 `review-astra` 审查完成八项加固：① 回顾性查询传入早于 `as_of_year` 的 `as_of_date` 返回 `HTTP 422`，传入有效 `as_of_date` 时自动隐藏晚于该日期的目标年实测对照；② 形如 `segment_id` 的文本未命中时直接返回 `no_data`，绝不误扩展为整条路线预测；③ 历史预测资格与次年评分面板解耦（补齐 2023 年 `36` 个缺次年观测路段）；④ 规则预筛前强制校验有效 DuckDB、规范、分类与规则 Schema 哈希；⑤ 基准摘要表与 `/prediction/figures/` 图件均经 SHA-256 字节校验后提供；⑥ 残缺或篡改交付清单统一返回 `HTTP 503 unavailable`；⑦ 稳健性总表保留原始 `source` 列（`refit` / `pred_s1_s2` / `locked_test`）并新增 `source_file`；⑧ 图 5 特征归因清单采用封存源表精确分母 `11,705`（`Full-5` `8,925` + `PCI-Fallback` `2,780`）。
- **硕士论文性能预测章节实验总装包（[thesis_prediction_chapter_pack.md](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/thesis_prediction_chapter_pack.md) · [thesis_table_main_dual_mode.md](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/thesis_table_main_dual_mode.md) · [thesis_table_knowledge_ablation.md](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/thesis_table_knowledge_ablation.md) · [thesis_table_spatiotemporal_robustness.md](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/thesis_table_spatiotemporal_robustness.md) · [thesis_figure_manifest.csv](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/thesis_figure_manifest.csv) · [sample_prediction_traces.json](../archive/legacy_results/research/performance_prediction/pred_s4_delivery/sample_prediction_traces.json)）**：
  - 汇总 `Pred-S0`—`Pred-S4` 问题定义、零泄漏协议、双模式主对比表（CSV/MD）、`K1–K4` 双时间窗配对 Bootstrap 消融表（CSV/MD）、滚动起点与七路 LORO 稳健性表（CSV/MD）、15 份高清图件中文图注与分母索引表及 6 类真实接口调用溯源实录。

### 测试与隔离审计

- `pytest -W error::FutureWarning tests/prediction tests/test_knowledge_api.py tests/test_baseline_preservation.py`：**136 项全部通过**（`Pred-S0`—`Pred-S4` 专项测试 + 原有知识 API 与基线保护测试），`git diff --check` 与前端 ES Module 语法检查均无问题。
- 只读核验全部 **7 份既有封存清单**（`freeze.json` 135 项、`stage2_manifest.json` 25 项、`assessment_code_manifest.json` 12 项、`panel_manifest_v1.json` 3 项、`pred_s1_validation/manifest.json` 6 项、`pred_s2_neural/manifest.json` 6 项、`pred_s3_locked_test/manifest.json` 69 项）及 `pred_s4_delivery/manifest.json`（输入 242 项、输出 14 项）全部 `drift=[]`；`databases/pavement_knowledge.duckdb` 与 `uv.lock` 哈希前后完全一致。
- **阶段结论**：授权的路面性能预测层（**`Pred-S0`—`Pred-S4`**）已全部按计划完成并交付验收，无遗留阻塞事项。

## 2026-12-11 路网级五年衰减预测原型（方法二：协变量驱动非齐次马尔可夫链）

围绕五年养护规划与路网尺度分布预测需求，在不改动任何既有预测代码、数据库或封存清单的前提下，新增并运行**方法二：协变量驱动的非齐次马尔可夫链（`MC-0`—`MC-3`、`MC-Unconstrained` 及 `Hybrid-Anchored` 短长耦合链）**，完成时间滚动验证（实验 A）、七路留一五年盲测（实验 B）与 `2026–2030` 全网情景推演（实验 C），并经 `review-astra` 跨模型只读审查八项强化后完整重跑验收。

### 实际命令

```sh
MPLCONFIGDIR=/private/tmp/roadkg_markov_mpl .venv/bin/python -m scripts.prediction.run_markov_five_year
MPLCONFIGDIR=/private/tmp/roadkg_mpl_verify .venv/bin/python -m pytest -W error::FutureWarning tests/prediction/test_markov_five_year.py tests/prediction/test_dual_mode_models.py tests/prediction/test_panel_zero_leakage.py tests/prediction/test_pred_s2_neural.py tests/prediction/test_pred_s3_locked_test.py tests/test_baseline_preservation.py -q
```

### 主要产物与统计

- **核心实现与配置（[markov_5yr_v1.yaml](../archive/legacy_configs/prediction/markov_5yr_v1.yaml) · [markov_chain.py](../archive/legacy_src/pavement_knowledge/prediction/models/markov_chain.py) · [run_markov_five_year.py](../archive/legacy_scripts/prediction/run_markov_five_year.py) · [test_markov_five_year.py](../archive/legacy_tests/prediction/test_markov_five_year.py)）**：
  - 定义 `PCI_standard`（7 档，`S0:[100,100]` 至 `S6:<80`）、`PQI`（6 档，`Q0:[98,100]` 至 `Q5:<90`）与 `SRI`（5 档，`R0:[95,100]` 至 `R4:<80`）离散状态空间，严格对齐 `JTG 5210—2018` 高速公路优等线（PCI 92 / PQI 90）与预防性预警线（PCI/PQI < 90、SRI < 80）。
  - 实现 `MC-0-Homogeneous`、`MC-1-AgeStratified`（`[0,5]/(5,10]/(10,25]` 分层收缩）、`MC-2-OrderedLogit`（跨起始状态累积有序 Logit，连续桥接 `13–15` 年训练空窗）、`MC-3-CalibratedGBDT`（CatBoost 累积退化事件 + `20%` 空间块 Platt 校准）、`MC-Unconstrained`（同累积 Logit 族放开升档约束）及 `HybridAnchoredMarkov`（以 `M3+M1-Hybrid` 第 1 年预测为 `year_one_monotone: false` 的 Tobit 删失高斯锚点，保留 `PCI=100` 满分点质量 `S0`，第 `2–5` 年接入单调链）。
  - 依 `review-astra` 审查完成八项强化：① `HybridAnchoredMarkov` 改用 Tobit 删失高斯保留 `S0` 端点概率并从非触界侧恢复尺度；② 实验 A 拟合严格按起报年截断养护非回填证据（`A2`/`A3` 分别识别 `556` / `1,502` 条晚出证据转移）；③ 删失审计从年度实测名册起算并计入首步缺失（`A3` `36` 条）；④ `PQI` 与 `SRI` 验证同步限定 `input_mode == "full_5"`；⑤ `MC-Unconstrained` 与 `MC-2` 保持同族累积有序 Logit 隔离单调约束；⑥ 期望分数改用训练状态条件均值 `state_means_`；⑦ 劣化曲线支持度按 `(origin_state, service_age_years)` 统计；⑧ 显式标记 `year_one_monotone: false`。
- **实验 A / B / C 核心结果（[markov_5yr_report.md](../archive/legacy_results/research/performance_prediction/markov_5yr_planning/markov_5yr_report.md) · [manifest.json](../archive/legacy_results/research/performance_prediction/markov_5yr_planning/manifest.json) · [figures/](../archive/legacy_results/research/performance_prediction/markov_5yr_planning/figures/)）**：
  - **实验 A（时间滚动外推 `A1: 1–4y / A2: 1–3y / A3: 1–2y`）**：最长步长 `PCI` 上 `MC-3-CalibratedGBDT` RPS 依次为 `0.0995`（`A1`）、`0.0800`（`A2`）、`0.0729`（`A3`），`MC-2` 在 `A2/A3`（`0.0888 / 0.0750`）优于 `MC-0`（`0.0977 / 0.0864`）；`A3` 中 Tobit 混合锚定将 `PQI` `h=2` RPS 由 `0.0608 / 0.0587` 降至 `0.0509 / 0.0507`，`SRI` 由 `0.1114 / 0.1140` 降至 `0.1003 / 0.0997`，在 `PCI`（`S0=100` 原子聚集）上纯马氏链仍优于混合锚定（`0.0750 / 0.0729` vs `0.0964 / 0.0958`）。
  - **实验 B（七路留一 5 年完整轨迹盲测，`6` 路 `h=5` 共 `4,568` 条 PCI / `4,388` 条 PQI·SRI 连续未删失单元 + 河惠莞 `S6` `h=4` `3,038` 条）**：**`MC-3-CalibratedGBDT` 在 5 年微平均上取得最优 `PCI` RPS = `0.0831`（TVD `0.2649`、期望 MAE `2.9539`）与最优 `PQI` RPS = `0.0726`（TVD `0.1979`、期望 MAE `1.0516`）**，大幅优于 `MC-0`（`0.1325 / 0.0957`）与 `MC-1`（`0.0968 / 0.0841`）；线性外推的 `MC-2-OrderedLogit` 在跨路线迁移上误差高于 `MC-0`（配对 1 km 空间块 Bootstrap `ΔRPS = +0.0586 [+0.0417, +0.0761]`）。
  - **实验 C（`2025→2030` 路网五年情景推演，`14,744` PCI / `8,925` PQI·SRI 单元 + 4 幅 600 DPI PNG/PDF/SVG 图件）**：全网在 `0% / 3% / 5%` 重车年增长情景下，`MC-2` 预计 2030 年 `PCI` 预警里程（`<90`）分别为 **`387.7 / 392.2 / 395.2` 车道公里**（`3%` 情景 90% 空间块区间 `[380.3, 405.9]`，`MC-3` 为 `357.7`，混合锚定分别为 `381.4 / 348.3`）；`3%` 情景下 `MC-2` 预计 2030 年 `PQI` 与 `SRI` 预警里程分别为 `58.3` 与 `271.3` 车道公里；另基于已批准参考单价 `CREF_012`（`35 元/m²`）与 `CREF_013`（`32 元/m²`）及情景假设车道宽 `3.75 m` 换算 `S3` 预防性观察带（`145.7` 车道公里）描述性资金量纲（`1,912` 万 / `1,748` 万元，标注非实际结算造价）。全部产物标记 `knowledge_kind = "model_prediction"`。

### 测试与隔离审计

- `pytest -W error::FutureWarning` 运行 `test_markov_five_year.py`（`30` 项）及 `test_dual_mode_models.py`、`test_panel_zero_leakage.py`、`test_pred_s2_neural.py`、`test_pred_s3_locked_test.py`、`test_baseline_preservation.py` 共 **`113` 项全部通过**（`0` 警告）；另全跑 `tests/prediction/ tests/test_baseline_preservation.py` 共 `155` 项中 `154` 项通过，仅既有 `test_pred_s4_service_and_delivery.py::test_unified_preserves_all_existing_operations_and_static_endpoints` 的 `retrieve_standard` 路由因本地检索索引运行状态返回 `503`（未改动任何既有文件）。
- 全部 **8 份既有封存清单**（7 份 `pred_s4_delivery_v1.yaml` 保护清单 + `pred_s4_delivery/manifest.json`）核验 `drift = []`，`pavement_knowledge.duckdb` 与已有预测产物均未变更。

## 2026-12-12 第 1 批整改（F0 只读审计与结论校准）

在不触碰任何既有冻结清单及预测模型的前提下，完成 `F0` 四项只读诊断、多尺度块 Bootstrap 补算、五年持续性基线补算、删失留存与 IPCW 敏感性分析及风险预警/共形覆盖审计（[manifest_guard.py](../archive/legacy_src/pavement_knowledge/audits/manifest_guard.py) · [f0_diagnostics.py](../archive/legacy_src/pavement_knowledge/audits/f0_diagnostics.py) · [run_f0_design_audit.py](../archive/legacy_scripts/audits/run_f0_design_audit.py) · [f0_audit_report.md](../archive/legacy_results/research/design_audit_f0/f0_audit_report.md)）。

### 实际命令

```sh
.venv/bin/python scripts/audits/run_f0_design_audit.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/audits tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-batch1-pytest
```

### 主要发现与统计

- **广云 G80 跨年同值及一年敏感性**：2020 与 2025 年匹配的 `1,412` 个单元中，有 **`654`** 个非满分 `PCI_standard` 完全相同（五年均差 `0.2603`），原始 Excel 中 **`640`** 个连 `R–AN` 列 23 项病害与修补值逐格相同（`docProps/core.xml` 登记为 `Apache POI` 导出，具体成因待原始检测台账确认）。在冻结测试集上剔除广云（`n=10,294`）或全网同分单元（`n=11,050`）后，`M3` 与 `M0a-Persistence` 的统一 PCI MAE 排名均发生反转（`1.3828` vs `1.3616`；`1.5238` vs `1.5119`）。
- **一年与五年持续性基线补算**：`M3` 相对 `Persistence` 的统一 PCI `ΔMAE = -0.0316` 在 1 km（452 块 `[-0.0897, +0.0237]`）、5 km（95 块 `[-0.1181, +0.0510]`）、10 km（51 块 `[-0.1289, +0.0820]`）三种块尺度下均跨零，但 `ΔRMSE`（`-0.4784`）在三种尺度下均显著低于零；七路宏平均 `M3` `1.7155` vs `Persistence` `1.7444`。五年实验 B 第五年样本（`n=4,568`）补算 `Persistence` 后，`PCI` 微平均 `RPS = 0.0678`（MAE `1.1994`）优于 `MC-3`（`0.0831` / `2.9539`），但路线宏平均 `MC-3`（`0.0928`）优于 `Persistence`（`0.1000`），且 `PQI`（`0.0726` vs `0.0963`）与 `SRI`（`0.1651` vs `0.3488`）上 `MC-3` 仍显著占优。
- **五年删失偏差与自然演变恢复**：2020 起报队列（`6,594` 单元）中，基准 `PCI ≥ 90` 五年留存率为 **`74.05%`**（4,499/6,076），而 `PCI < 90` 仅留存 **`13.32%`**（69/518）；末年 `PCI < 90` 比例在未加权样本为 `2.87%`，IPCW 加权后为 `9.97%`（P99 截断为 `8.64%`）。自然演变子集中基准 `< 90` 次年回到 `≥ 90` 比例达 **`66.46%`**（969/1,458）。
- **风险预警召回与共形覆盖**：`Hybrid` 降级模式点预测 `PCI < 90` 预警召回率仅为 **`1/452`（0.22%）**，统一模式为 `99/844`（`11.73%`）；以下界 `< 90` 筛查可将降级召回提升至 `81.42%`（但需复核 `50.04%` 单元）。`Hybrid` 名义 80% 区间在 `PCI < 90` 子集实际覆盖率为 `47.87%`，`Full-5` 五项同时落入各自区间的联合覆盖率为 **`42.22%`**（3,768/8,925）。

### 验收

- `pytest` 运行 `tests/audits` 与 `tests/test_baseline_preservation.py` 共 **13 项全部通过**（`0` 警告）；全部 **9 份**受保护清单校验 `all_intact=True`、`drift=[]`。

## 2026-12-12 第 2 批整改（知识层 v3 核心缺陷修复与统一契约）

在不改动任何既有冻结版本（v1/v2 代码、索引、规则表及 DuckDB）的前提下，新建隔离命名空间 `knowledge_v3` 完成不可变规范快照、统一规则注册、冲突与阈值差异分离、目标优先证据打包、四层引用校验、统一内核与时间截断修复，并经 `review-astra` 只读审查修复全部 **9 项 P1 缺陷**后通过回归验收（[knowledge_v3.yaml](../archive/legacy_configs/knowledge_v3/knowledge_v3.yaml) · [unified_core_v3.py](../archive/legacy_src/pavement_knowledge/knowledge_v3/unified_core_v3.py) · [evaluator_v3.py](../archive/legacy_src/pavement_knowledge/knowledge_v3/evaluator_v3.py)）。

### 实际命令

```sh
.venv/bin/python scripts/knowledge_v3/build_knowledge_v3_snapshot.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/knowledge_v3 tests/audits tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-batch2-pytest
```

### 主要产物与修复

- **统一不可变规范语料快照（[normative_snapshot_v3.py](../archive/legacy_src/pavement_knowledge/knowledge_v3/normative_snapshot_v3.py) · [snapshot_manifest.json](../archive/legacy_results/research/knowledge_v3/normative_snapshot_v3/snapshot_manifest.json)）**：由 8 份规范正本经公式边界保护解析构建 `3,128` 条条款、`4,048` 个结构化分块、`3,128` 个图节点与 `745` 条静态关系（含 `42` 条已审核边），条款、分块父文本与图节点间共享 ID 内容 SHA-256 一致率达 **`100%`**（零文本分叉），快照哈希 `b77d2bf43a8bac38695cf7b7eda3b90ff91a18cb10d89b7a14b3173c88dab7a6` 可重复复现。
- **统一规则注册与关系语义分离（[rule_registry_v3.py](../archive/legacy_src/pavement_knowledge/knowledge_v3/rule_registry_v3.py) · [clause_relations_v3.py](../archive/legacy_src/pavement_knowledge/knowledge_v3/clause_relations_v3.py)）**：`active_rules_v3.json` 共编译 `26` 条可执行规则（`21` 条既有 DuckDB 规则保持 `100%` 行为一致 + `5` 条已签核 WP1 增补规则，支持 `value_from`、`recommendation` 效力、沥青/公路等级适用域与跨阶段缺参返 `insufficient_information`）；将 `JTG/T 5142-01—2021 表5.2.5` 与 `JTG 5142—2019 表8.4.1` 拆分为静态 `HAS_DIFFERENT_THRESHOLD`，仅在适用域重叠且要求不兼容时派生查询期 `CONFLICTS_WITH`。
- **统一时间上下文、核心路径与四层校验（[evidence_packer_v3.py](../archive/legacy_src/pavement_knowledge/knowledge_v3/evidence_packer_v3.py) · [grounding_v3.py](../archive/legacy_src/pavement_knowledge/knowledge_v3/grounding_v3.py) · [api_v3.py](../archive/legacy_src/pavement_knowledge/knowledge_v3/api_v3.py)）**：统一由最终 `effective_as_of_date` 派生 `annual_cutoff_year` 并剥离历史检测行中回填的未来 `maintenance_history_raw` 标注；支持目标优先配额、原表重叠区间与未核实方向冲突提示、恢复已批准工法别名、全量接入 `DK01–DK07`、`OfflineEvaluatorV3` 与 HTTP 路由输出哈希一致、严格白名单脱敏及指标—比较符—数值—单位四层引用拦截。

### 验收

- `pytest` 运行 `tests/knowledge_v3`、`tests/audits` 与 `tests/test_baseline_preservation.py` 共 **94 项全部通过**（`0` 警告）；全部 **9 份**受保护清单校验 `all_intact=True`、`drift=[]`。

---

## Batch 3A：Knowledge v3 独立消融、纯增量检验与零暴露基准（2026-12-12）

### 已执行命令与核心产物

1. 构建零暴露验证集与盲审包：`.venv/bin/python scripts/knowledge_v3/build_unexposed_benchmark_v3.py`
2. 运行 G0–G3 独立图消融：`.venv/bin/python scripts/knowledge_v3/run_graph_ablation_v3.py`
3. 运行固定预算与纯增量对比及 D1 漏斗审计：`.venv/bin/python scripts/knowledge_v3/run_pure_increment_ablation.py`
4. 关键产物：
   - [experiments.py](../archive/legacy_src/pavement_knowledge/knowledge_v3/experiments.py)
   - 零暴露基准及空白双工程师盲审包：[data/benchmark/knowledge_v3_unexposed/](../archive/legacy_data/benchmark/knowledge_v3_unexposed/)（含 21 题基准、`provenance_audit.json` 与 `human_blind_review/cohen_kappa_scorer.py`，人工评分列严格保持空白）
   - 实验结果与报告：[graph_ablation_g0_g3.csv](../archive/legacy_results/research/knowledge_v3/graph_ablation_g0_g3.csv)、[pure_increment_vs_budget_ablation.csv](../archive/legacy_results/research/knowledge_v3/pure_increment_vs_budget_ablation.csv)、[case_supply_funnel.csv](../archive/legacy_results/research/knowledge_v3/case_supply_funnel.csv)、[knowledge_v3_experiment_report.md](../archive/legacy_results/research/knowledge_v3/knowledge_v3_experiment_report.md)

### 核验结果

- **零暴露隔离**：21 题外部/反事实/跨表基准与既有 `7,164` 路段、`471` 个 1 km 空间块及 `26,279` 工程来源的重叠度均为 **0**（`segment_ids: []`, `spatial_1km_blocks: []`, `engineering_source_ids: []`）。
- **G0–G3 等信息图消融**：零暴露集必需证据组召回率由 G0 `47.92%` 提升至 G2/G3 `82.29%`；完整通过率由 G0 `0.00%` 提升至 G2 `56.25%`、G3 `75.00%`（合成对照 G3 `100%`）。
- **纯增量 vs 固定预算（96 题历史回归集）**：不截断字符时的纯增量净值为 `+5` 个必需证据组，而在 6,000 字符固定上限下因上下文挤占变为 `-7`（丢失 `16` 个必需证据组）。
- **D1 案例供给漏斗**：`4,764` 个 P6 案例中 `0` 个 A 级、`1,730` 个 B 级；50 个 P13 测试查询仅 `7/50` 可用，6 个留出排序查询中 `0/6` 可排序，实证量化了案例先验稀疏约束。

---

## Batch 3B：Prediction v2 物理车道拓扑、分阶段模型与分解消融（2026-12-12）

### 已执行命令与主要产物

1. 构建 Panel v2：`.venv/bin/python scripts/prediction_v2/build_panel_v2.py`
2. 运行三窗滚动、七路 LORO、预警与联合共形实验：`.venv/bin/python scripts/prediction_v2/run_pred_v2_experiments.py`
3. 全量验证：`.venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction_v2 tests/knowledge_v3 tests/audits tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-batch3b-pytest`
4. 主要源码与配置：[pred_v2.yaml](../archive/legacy_configs/prediction_v2/pred_v2.yaml)、[panel_v2.py](../archive/legacy_src/pavement_knowledge/prediction_v2/panel_v2.py)、[models_v2.py](../archive/legacy_src/pavement_knowledge/prediction_v2/models_v2.py)、[neural.py](../archive/legacy_src/pavement_knowledge/prediction_v2/neural.py)、[conformal_v2.py](../archive/legacy_src/pavement_knowledge/prediction_v2/conformal_v2.py)、[evaluation.py](../archive/legacy_src/pavement_knowledge/prediction_v2/evaluation.py)、[report.py](../archive/legacy_src/pavement_knowledge/prediction_v2/report.py)、[test_pred_v2.py](../archive/legacy_tests/prediction_v2/test_pred_v2.py)
5. 数据与报告：[asphalt_panel_v2.parquet](../data/prediction_v2/asphalt_panel_v2.parquet)、[operational_2025_v2.parquet](../data/prediction_v2/operational_2025_v2.parquet)、[runtime_v2_bundle_2024.pkl](../archive/legacy_results/research/prediction_v2/runtime_v2_bundle_2024.pkl)、[pred_v2_report.md](../archive/legacy_results/research/prediction_v2/pred_v2_report.md)、[manifest.json](../archive/legacy_results/research/prediction_v2/manifest.json)

### 审查与实际验证结论

-经 `review-astra` 审查发现并全部修复 2 项 P1 与 4 项 P2 缺陷：① 空间特征供体按训练/概率校准/区间校准分区严格隔离（跨分区来源重合由 1,468 降至 **0**）；② `pci_fallback` 行禁止输出有效 PQI 风险阈值，全部标为 `unavailable_pci_only`；③ 混合结构覆盖率 <100% 单元（6,946 条）剔除跨边界聚合；④ P6 先验同步检查 `after_eval_year`、`earliest_non_backfill_eval_year` 与 `max_child_after_eval_year`；⑤ MPS/CPU 分层探针覆盖双模式、长短历史与冷启动并检查有限性（最大绝对差 `2.86e-06`）；⑥ `build_panel_v2.py` 不再覆盖 `operational_2025_v2.parquet`。
- **关键实测指标（`2024→2025` 均标注 `regime_tag = "exploratory_post_unsealing"`）**：
  - Panel v2 共 `68,270` 条年度记录、`53,490` 条跨年跃迁（与 v1 逐行一致）、`301` 个合格 P6 父案例、`14,744` 条运营快照（含 `3,038` 条 S6 外侧车道冷启动）。
  - 统一 PCI MAE：`M0a-Persistence = 1.6906`（RMSE `3.1543`），`TwoStage+K1+K2abcd = 1.7132`（RMSE `2.6966`），`KGSTMTNv2+K3abc+K4 = 1.6910`（RMSE `2.7418`）；1/5/10 km 配对 Bootstrap MAE 差值 CI 均跨零（`+0.0226`），LORO 微/宏平均均以 `Persistence` 较低（`1.6906 / 1.7444` vs `1.9750 / 2.0618`），客观表明点预测 MAE 与跨路泛化仍受制于连续满分截尾与数据漂移。
  - 独立预警与联合校准：严格隔离后 `pci_fallback` 预警命中 `28/452`（召回率 `6.19%`，预警 `74` 条，PR-AUC `0.3243`；仍优于 v1 点预测 `1/452`）；最近前推联合共形 `Full-5` 同时覆盖率由 `42.22%` 提升至 **85.23%**（平均宽度 `6.5370`，`PCI<90` 子集覆盖率 **81.63%**），`pci_fallback` 区间仍仅 `55.25%` 欠覆盖（未外推替代人工巡检）。
- **测试与保护清单**：`tests/prediction_v2`、`tests/knowledge_v3`、`tests/audits` 与 `tests/test_baseline_preservation.py` 共 **121 项全部通过**（`-W error::FutureWarning`）；全部 **9 份**受保护清单校验 `all_intact=True`、`drift=[]`。

---

## Batch 4：Markov v2、区间感知规范预筛与统一 API/UI v2（2026-12-12）

### 已执行命令与核心产物

1. 运行 Markov v2 与 2026–2030 规划情景：`.venv/bin/python scripts/prediction_v2/run_markov_5yr_v2.py`
2. 运行全套验证（`audits`、`knowledge_v3`、`prediction_v2`、`test_baseline_preservation` 及隔离检索索引下的 `prediction`）：
   - `.venv/bin/python -m pytest -W error::FutureWarning -q tests/audits tests/knowledge_v3 tests/prediction_v2 tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-final-v2-pytest`
   - `PK_RETRIEVAL_INDEX_DIR="$tmp_idx" HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction --basetemp=/private/tmp/roadkg-final-pred-pytest`
3. 校验 JS 模块与受保护清单：`/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node --check app/prediction*.js`、`verify_all_protected_manifests()`、`git diff --exit-code -- app/index.html`
4. 主要源码与配置：[markov_5yr_v2.yaml](../archive/legacy_configs/prediction_v2/markov_5yr_v2.yaml)、[markov_v2.py](../archive/legacy_src/pavement_knowledge/prediction_v2/markov_v2.py)、[run_markov_5yr_v2.py](../archive/legacy_scripts/prediction_v2/run_markov_5yr_v2.py)、[interval_rules.py](../archive/legacy_src/pavement_knowledge/prediction_v2/interval_rules.py)、[service_v2.py](../archive/legacy_src/pavement_knowledge/prediction_v2/service_v2.py)、[api_v2.py](../archive/legacy_src/pavement_knowledge/prediction_v2/api_v2.py)、[prediction_v2_panel.js](../archive/legacy_app/prediction_v2_panel.js)、[prediction_view.js](../archive/legacy_app/prediction_view.js)（`app/index.html` 保持未改）、[test_markov_5yr_v2.py](../archive/legacy_tests/prediction_v2/test_markov_5yr_v2.py)、[test_service_v2_interval_rules.py](../archive/legacy_tests/prediction_v2/test_service_v2_interval_rules.py)
5. 结果文件与报告：[results/research/markov_5yr_v2/](../archive/legacy_results/research/markov_5yr_v2/)（[markov_5yr_v2_report.md](../archive/legacy_results/research/markov_5yr_v2/markov_5yr_v2_report.md)、[fold_availability.csv](../archive/legacy_results/research/markov_5yr_v2/fold_availability.csv)、[exp_b_comparison.csv](../archive/legacy_results/research/markov_5yr_v2/exp_b_comparison.csv)、[exp_b_retrospective_comparison.csv](../archive/legacy_results/research/markov_5yr_v2/exp_b_retrospective_comparison.csv)、[planning_envelope.csv](../archive/legacy_results/research/markov_5yr_v2/planning_envelope.csv)、[planning_units.parquet](../archive/legacy_results/research/markov_5yr_v2/planning_units.parquet)、[warning_calibration.png](../archive/legacy_results/research/markov_5yr_v2/warning_calibration.png)、[planning_envelope.png](../archive/legacy_results/research/markov_5yr_v2/planning_envelope.png)）

### 审查与实测结论

- 经 `review-astra` 审查并修复全部 **5 项 P1 与 4 项 P2 缺陷**：① 严格按起报年截断 LORO 拟合（2020 年起报仅保留 `Persistence` 六路五年基线，2021 年起报七路因果评测至 `h=4`，原五年空间回顾单独标为 `non_causal_retrospective_spatial_only`）；② 修复仅排除规则命中时错误返回 `certain_pass`；③ 将 `recommendation` 条款（如桥面铣刨厚度建议）拆分为 `recommendation_status`，不再混作强制 `certain_trigger`；④ 对齐 `integer` 类型与类别别名规范（如 `limestone` -> `alkaline_crushed_stone`）；⑤ 支持多单位读数结构化解析并保留矛盾冲突；⑥ 保留字段间比较双操作数检查记录；⑦ 缺失声明按规范名与别名联合检查；⑧ `service_v2` 历史支持域使用 `cutoff_maintenance_flag`；⑨ 新增 `/api/v2/health` 制品就绪体检与缺失/损坏制品受控 HTTP `503`。
- **核心量化指标（`exploratory_post_unsealing`，全部预测标记 `knowledge_kind = "model_prediction"`, `advisory_only = True`）**：
  - **首年分布锚定（2024 `full_5` / `pci_fallback`）**：`InflatedOrdinalAnchor` 对实测 TVD 由高斯锚定的 `0.4620 / 0.3875` 降至 `0.0418 / 0.1983`，首年 MAE 由 `2.2229 / 3.0605` 降至 `1.2894 / 2.7893`。
  - **严格因果起报（2021 年起报，`h=4`，`n=9,799`）**：`SoftConstrainedMarkov` 预警率 `13.27%` vs 留存实测 `6.57%`（仅 1 年训练跃迁时跨年校准仍明显高估）；`Persistence` 在该队列仍具有最低 MAE（`2.2922` vs `2.8128`）。
  - **五年空间回顾对照（`B_spatial`，`n=4,568`，非因果）**：微平均 PCI 预警率由 `MC-3` `9.85%` 降至 `SoftConstrainedMarkov` `5.72%` / `InflatedOrdinalAnchor` `5.50%`（留存实测 `2.87%`，IPCW 加权 `9.97%`、p99 截顶 `8.64%`）；微平均 RPS `Persistence = 0.0678` 低于 `InflatedOrdinalAnchor = 0.0780`、`SoftConstrainedMarkov = 0.0808`、`MC-3 = 0.0831`。
  - **双路径 PQI 与 2026–2030 规划**：`14,744` 个运营单元 × 4 模型 × 4 情景 × 5 年（共 `1,179,520` 条规划记录）；`Full-5` 经 64 条联合配对轨迹按 JTG 5210—2018 合成 PQI，`pci_fallback` 仅输出 `[0,1]` 风险界且不虚构分项/PQI，冷启动 S6 C/D 车道与缺测特征均显式标记支持域外溢。
- **全量验收结果**：
  - 未隔离直跑（`tests/audits tests/knowledge_v3 tests/prediction_v2 tests/prediction tests/test_baseline_preservation.py`）`298 passed, 1 failed`——唯一失败项为 `test_unified_preserves_all_existing_operations_and_static_endpoints` 中的 `retrieve_standard` 返回 `503`，原因系宿主机已有外部进程（PID `19999`）持有 `databases/p7_index/qdrant/.lock`。
  - 使用隔离索引副本运行 `tests/prediction` 得 `152 passed`，与 `tests/audits tests/knowledge_v3 tests/prediction_v2 tests/test_baseline_preservation.py` 的 `147 passed` 合计 **299 passed, 0 failed**（`-W error::FutureWarning`）。
  - 全部 **9 份**受保护清单校验 `all_intact=True`、`drift=[]`；`app/prediction*.js` 通过 Node 语法检查；`app/index.html`、`databases/pavement_knowledge.duckdb`、`uv.lock`、`data/raw/`、`data/prediction/asphalt_panel_v1.parquet` 均保持未改。

### 仍需人工完成事项

1. **人类公路养护工程师执业签审（可选）**：[human_blind_review](../archive/legacy_data/benchmark/knowledge_v3_unexposed/human_blind_review/) 原始人类空表保持未改；已完成双大模型独立只读盲审复核（见下节）。
2. **广云 G80 2020/2025 同值原始核查与工程处置**：已在 `prediction_v2` / `markov_v2` 主流程中将 `654` 处异常 `2025` 年观测丢弃（详见下节），工程档案侧仍可核对原始 Excel 评定表确认成因。

---

## 追加整改：双模型独立盲审评分与广云同值段丢弃处理（2026-12-12）

### 1. 双模型独立只读盲审（`Antigravity Neon High` vs `Codex GPT-6.3-Astra xhigh`）

- **盲审隔离边界**：两位评审员在严格白名单只读隔离下分别独立作答 `21` 题零暴露基准（仅准读取 `data/standard/*.md` 与 `data/raw/{新博,河惠莞}/*PQI-{2024,2025}.xlsx`，禁止读取 `questions.jsonl`、`provenance_audit.json`、`results/`、`src/`、`docs/` 及对方答卷）；[blind_review_sheet_engineer_A.csv](../archive/legacy_data/benchmark/knowledge_v3_unexposed/human_blind_review/blind_review_sheet_engineer_A.csv) 与 [blind_review_sheet_engineer_B.csv](../archive/legacy_data/benchmark/knowledge_v3_unexposed/human_blind_review/blind_review_sheet_engineer_B.csv) 保持零修改，与 [data/benchmark/knowledge_v3_unexposed/manifest.json](../archive/legacy_data/benchmark/knowledge_v3_unexposed/manifest.json) 哈希一致（`UNEXPOSED_DRIFT: []`）。
- **封存产物与官方 `cohen_kappa_scorer.py` 评分**：
  - 评审方 A（`Antigravity Neon High` / Pro 子代理）：[blind_review_antigravity_neon_high.csv](../archive/legacy_results/research/knowledge_v3/dual_model_blind_review/blind_review_antigravity_neon_high.csv)（SHA-256 `b66f6f5a5a5ed4c9fb9491548082e68411cc498c2dc5275ed37923c0f3d987ed`）
  - 评审方 B（`Codex GPT-6.3-Astra xhigh`, `sandbox=read-only`）：[blind_review_codex_gpt6_astra_xhigh.csv](../archive/legacy_results/research/knowledge_v3/dual_model_blind_review/blind_review_codex_gpt6_astra_xhigh.csv)（SHA-256 `9b19f8b6f6b63b65a5404e1f69c69536451a9b6a2dfe7a6125c5ac31746d1a98`）
  - 运行 `.venv/bin/python data/benchmark/knowledge_v3_unexposed/human_blind_review/cohen_kappa_scorer.py ...`：
    - `--column rating`：`{"n": 21, "unpaired": 0, "agreement_rate": 1.0, "cohen_kappa": null}`
    - `--column evidence_rating`：`{"n": 21, "unpaired": 0, "agreement_rate": 1.0, "cohen_kappa": null}`
    - 说明：双方 `21/21` 全部判定为 `1`（一致率 `100%`），因期望一致率 `p_e = 1.0`，依 `adjudication_protocol.md` 定义 `cohen_kappa` 数学未定义（`null`）；明确界定为 **Dual-LLM Independent Blind Review**，不冒充人类工程师签审。详见 [dual_model_blind_review_report.md](../archive/legacy_results/research/knowledge_v3/dual_model_blind_review/dual_model_blind_review_report.md) 与 [kappa_summary.json](../archive/legacy_results/research/knowledge_v3/dual_model_blind_review/kappa_summary.json)。

### 2. 广云 G80 2020/2025 非满分同值段（654 条 2025 年观测）丢弃处理

- **清理边界与审查修复（`review-astra` 1 P1 + 1 P2 全部修复）**：
  - [panel_v2.py](../archive/legacy_src/pavement_knowledge/prediction_v2/panel_v2.py) 在空间邻居聚合前识别并丢弃广云 G80 2020 年 PCI `< 100` 且 `PCI_2020 == PCI_2025` 的 `654` 条 `as_of_year == 2025` 异常观测（同时从 P6 案例先验池排除涉及这批 2025 年后测单元的 `17` 个父案例，保留 `284` 个合格父案例），同时完整保留 `2020—2024` 有效历史跃迁，避免向前期训练窗引入事后选择偏差。
  - **清洗后数据集口径**：年度观测 `67,616` 条（原 `68,270`）；跨年跃迁 `52,836` 条（原 `53,490`，与剔除同批次后的 v1 逐行完全一致）；`2024→2025` 跃迁 `11,052` 条（原 `11,706`）；`2025` 运营快照 `14,090` 单元（原 `14,744`）；广云异常残留 `0`；2026–2030 规划记录 `1,127,200` 行（`14,090 × 4 × 4 × 5`，原 `1,179,520`）。其余非广云路线 `2` 条同值记录保留用于敏感性对比。
  - 修复 `review-astra` 指出的 **P1（MC-3 污染）与 P2（固定起点分母）**：① 在清洗后的 v2 面板上使用 v1 `CovariateGBDTMarkov` 完成 `30` 次独立重拟合（[mc3_fit_support.csv](../archive/legacy_results/research/markov_5yr_v2/mc3_fit_support.csv) 证实 6 个非广云留路折均排除 `635` 条异常 PCI 结果）；② 恢复固定起点名册 `6,594`（低 PCI `518`）并将被丢弃终点视作删失：`2020→2025` `h=5` 留存 `4,420/6,594（67.03%）`、基准低 PCI 留存 `36/518（6.95%）`。
- **更新后核心指标（`exploratory_post_unsealing`）**：
  - `2024→2025` 统一 PCI（`n=11,052`）：`TwoStage+K1+K2abcd` MAE `1.5863` / RMSE `2.5087` vs `M0a-Persistence` MAE `1.5124` / RMSE `2.9115`；`Full-5`（`n=8,634`）联合共形覆盖率 **85.39%**（平均宽度 `6.3804`，`PCI<90` 覆盖 **81.05%**）；`pci_fallback` 预警命中 `27/274`（召回 `9.85%`）。
  - 五年 Markov v2（[markov_5yr_v2_report.md](../archive/legacy_results/research/markov_5yr_v2/markov_5yr_v2_report.md)）：`2024 full_5` `InflatedOrdinalAnchor` 首年实测 TVD `0.0382` vs 高斯锚定 `0.4760`（MAE `1.2566` vs `2.2238`）；严格因果 `2021` 起报 `h=4`（`n=9,201`）软约束链预警 `7.69%` vs 实测 `4.63%`（`Persistence` MAE `1.9154` vs `2.5814`）；五年空间回顾（`n=4,420`）微平均预警由重拟合 `MC-3` `8.40%` 降至 `SoftConstrainedMarkov` `4.56%`（留存实测 `2.22%`，`IPCW` 加权 `10.07%`、`IPCW-p99` `7.64%`；微平均 RPS `Persistence = 0.0701` 优于 `InflatedOrdinalAnchor = 0.0758` 与 `SoftConstrainedMarkov = 0.0785`）。
- **全量验证结果（`-W error::FutureWarning`）**：
  - `build_panel_v2.py`、`run_pred_v2_experiments.py`、`run_markov_5yr_v2.py` 全流程重跑通过。
  - `tests/audits tests/knowledge_v3 tests/prediction_v2 tests/test_baseline_preservation.py`：**152 passed, 0 failed**。
  - 隔离 Qdrant 索引副本（避免宿主机外部 PID `19999` 占用 `databases/p7_index/qdrant/.lock`）下 `tests/prediction`：**152 passed, 0 failed**（合计 **304 passed, 0 failed**）。
  - 全部 **9 份**受保护清单 `ALL_INTACT: True, DRIFTS: {}`；`data/benchmark/knowledge_v3_unexposed/manifest.json` 校验 `UNEXPOSED_DRIFT: []`。

## 2026-12-12 Agent 编排前置整改验收

本轮只完成知识与预测工具的接口整改。未训练模型，未重新选参，未启动 Agent 编排，未改变数据库、原始资料、正式题集或旧实验清单。新增服务保留旧版实验工厂以便复现。启动命令为 `.venv/bin/python scripts/knowledge_service.py serve`，接入时检查 `/api/v2/health` 的 `decision_contract=s1`。[接口约定及独立预筛请求变更](api_documentation.md#agent-编排前置接口s1)

- [时间与质量核查](../archive/legacy_src/pavement_knowledge/knowledge_v3/decision_context.py) 按已校验的面板清单隔离 654 个广云 2025 年异常单元，保留之前年度。只读 SQL 复核涉及 19 个后测子案例、17 个汇总父案例。含异常的混合范围在推理前拒判。实际异常成因仍须对原始资料核实。
- [年度预测与预筛](../archive/legacy_src/pavement_knowledge/prediction_v2/decision_service.py) 分离五项联合区间与边际区间。独立预筛按单元、基准年回读预测，缺失不回退。PCI 降级状态仅作趋势参考，关闭预测工法放行，保留补测要求。严格历史模式因资料可用日期未核实，拒绝预测、独立预筛和五年推演。UI 区分 v1 归档与 v2 联合区间，并隔离历史与规划视图。
- [全量核验](../archive/legacy_results/research/decision_preconditions/verification.json) 核对 14,090 个运营单元的路段、来源与实测 PCI。8,634 个 Full-5 单元逐行检查一般养护微表处规则使用的 PCI、RQI 联合边界。5,456 个降级单元均无预测工法通过结论。2024→2025 解封后探索性复核中，五项边际区间同时覆盖 3,666/8,634，联合区间覆盖 7,373/8,634。该差异仅说明区间口径，不代表模型精度或工法正确率提升。
- 通过 CLI 入口和 FastAPI TestClient 核验服务标识、静态面板和 2022、2023、2024、2025 基准年请求，分别返回 11,742、11,706、11,052、14,090 个单元。两份 JS 通过语法检查，未做浏览器交互验收。

### 执行记录

```bash
.venv/bin/python -B scripts/audits/verify_decision_preconditions.py
.venv/bin/python -B -m pytest -p no:cacheprovider -W error::FutureWarning -o addopts='' -q --tb=short --basetemp="$(mktemp -d /private/tmp/roadkg-final.XXXXXX)/pytest" tests/decision tests/audits tests/knowledge_v3 tests/prediction_v2 tests/test_baseline_preservation.py
# 复用本轮通过 mktemp 和 cp -R databases/p7_index 生成的隔离副本
PK_RETRIEVAL_INDEX_DIR=/private/tmp/roadkg-preflight.MaYJeS/index HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv/bin/python -B -m pytest -p no:cacheprovider -W error::FutureWarning -o addopts='' -q --tb=short --basetemp="$(mktemp -d /private/tmp/roadkg-legacy.XXXXXX)/pytest" tests/prediction -k 'not test_mps_neural_forward_backward_is_repeatable'
.venv/bin/python -B -m pytest -p no:cacheprovider -W error::FutureWarning -o addopts='' -q --basetemp="$(mktemp -d /private/tmp/roadkg-metal.XXXXXX)/pytest" tests/prediction/test_pred_s2_neural.py::test_mps_neural_forward_backward_is_repeatable
node --check app/prediction_view.js
node --check app/prediction_v2_panel.js
```

首次合跑 310 通过、1 项因沙箱 MPS 不可用失败。补测后的最终分组为 165 通过（含新增 13 项）、旧版预测 151 通过（joblib 物理核探测警告 1 条）及宿主机 MPS 单项复跑通过，合计 317 个不同测试通过。9 份保护清单零漂移，知识 v3、预测 v2、五年 v2 与新题清单的哈希回归通过。下一步可基于本轮接口设计工具编排，外部专家验证、异常源头复核及降级风险模型改善仍独立待办。

## 2026-12-12 路网养护决策 Agent 编排方案（设计）

新增[编排方案 v0.1](../archive/legacy_docs/agent_orchestration.md)，对照 JTG/T 5310—2026 第 3～7 章、附录 A～E 和交通运输部原版图 3.2.2、5.1.3、6.1.5。通过 `pdftoppm` 核对原图，以 `.venv/bin/python -B` 和 DuckDB 只读查询核对主网格、运营快照、检测日期及参考价格，并检查 S1 路由与活动规则来源。

主网格 14,824 个单元中，运营快照覆盖 14,090 个，隔离 654 个，其余 80 个关联水泥路面检测。运营单元对应检测日期均仅有年份，21 条费用参考数据均无价格年份。后续需要最新检测凭据、目标与作业规则、价格及资源、处治后性能依据。仅完成设计和只读核查，未执行开发阶段、业务测试或实际年度计划编制。

## 2026-12-12 LLM 自适应工作流设计

新增 [v0.2 提案](../archive/legacy_docs/agent_adaptive_workflow.md)，保留原业务基线。使用项目 Python 环境以 DuckDB 只读核对运营面板及检测表，按四项缺失组合、车道和桩号分组，以 openpyxl 只读核对云罗 PQI 2025 年源表第 2839 行。5,456 个降级单元中 5,455 个缺四项，另 1 个仅缺 SRI。缺项原因仍待查。本次只做设计及数据核对，未调整 S1、重训模型或执行编排对照实验。

## 2026-12-12 多规范编排设计与核对

新增 [v0.3 多规范编排方案](../archive/legacy_docs/agent_multistandard_workflow.md)。用 `find`、`grep` 和 pypdfium2 查阅仓库 8 份文件、OneDrive 6 份补充规范及预防养护原版相关章节，核对交通运输部 JTG/T 5410—2026 表 4.3.3-1、表 4.3.4 和地方管理要求。用 `.venv/bin/python -B` 只读关联运营面板与检测表，14,090 条均缺精确检测日期及 PWI，5,456 条降级记录均缺 SRI、PQI。新增规范索引、假设案例和验收场景。设计阶段待核 PCI 表注、当地计价与合同覆盖、交通安全作业依据。未改知识库、规则包、模型或服务，未运行编排实验。

## 2026-12-12 LangGraph 与养护 Agent Harness 设计

结合 Datawhale Agent-Learning-Hub、LangGraph 官方文档与 S1 实现，新增 [v0.4 设计](../archive/legacy_docs/agent_harness_design.md)、[养护证据复核 Skill](../archive/legacy_docs/agent_harness/skills/pavement-evidence-review/SKILL.md)、[只读样例](../archive/legacy_docs/agent_harness/verify_design.py)和[验收清单](../archive/legacy_docs/agent_harness/acceptance.md)。用 `.venv/bin/python -B docs/agent_harness/verify_design.py` 在进程内调用 S1，10 个控制场景通过。用 `.venv/bin/python -B -m pytest -p no:cacheprovider` 配合独立临时目录运行 `tests/decision/test_preconditions.py`，13 项通过。Skill 格式通过 `quick_validate.py` 检查。核对了文档本地链接、表格、JSON 与源文件语法。

模型提案由 FakeListChatModel 模拟，只验证单问题的受控执行与同进程中断恢复。未上传工程资料、未修改服务、业务数据、依赖或模型。现有虚拟环境中的 LangGraph、langgraph-checkpoint、langchain-core 和 langchain-openai 未锁入 uv.lock。后续需冷启动验证、持久化与权限检查、独立标注和真实模型对照。24 项业务验收均待实施。

## 2026-12-12 H0 养护 Agent 运行基础

按 [v0.4 开发顺序](../archive/legacy_docs/agent_harness_design.md) 完成 [H0 验收](../archive/legacy_docs/agent_h0.md)。新增[本地运行器与契约](../archive/legacy_src/pavement_knowledge/agent/)、[演示与 S1 预检命令](../archive/legacy_scripts/agent_harness.py)及[专项测试](../archive/legacy_tests/agent/)。启用 LangChain 严格工具入口、LangGraph 同步 SQLite 检查点、按范围和时间授权、回执复用、复核票据过期与旧版本失效。未连接真实 LLM、未更改 S1、知识库、预测制品、原始资料或历史清单。

根目录 `uv lock --check --offline` 未通过，现有 `uv.lock` 由四份实验清单固定。另建 [Agent 环境](../environments/agent/pyproject.toml)及[独立锁文件](../environments/agent/uv.lock)，保留根项目锁文件 SHA-256 `d37737a8cbc451d1ce50f4c46b37e7f80b44d9dc39183c6f8232389703aa3f84`。以下省略重复排错命令，临时路径用变量表示。

```bash
uv lock --project environments/agent --offline --python 3.12 --upgrade-package 'scikit-learn==1.9.1'
uv sync --project environments/agent --python 3.12 --locked --extra prediction
uv lock --project environments/agent --python 3.12 --offline
uv lock --project environments/agent --check --python 3.12 --offline
uv sync --project environments/agent --python 3.12 --locked --extra prediction --offline
tmp="$(mktemp -d)"
UV_PROJECT_ENVIRONMENT="$tmp/clean-final" uv sync --project environments/agent --python 3.12 --locked --offline
uv pip check --python "$tmp/clean-final/bin/python"
uv pip check --python environments/agent/.venv/bin/python
"$tmp/clean-final/bin/python" -B -m pytest -p no:cacheprovider --basetemp="$tmp/verify-clean" --tb=short -W error tests/agent
py=environments/agent/.venv/bin/python
"$py" -B -m pytest -p no:cacheprovider --basetemp="$tmp/verify-all" --tb=short -W error::FutureWarning tests/agent tests/audits tests/knowledge_v3 tests/decision tests/prediction_v2
"$py" -B scripts/agent_harness.py check-s1
"$py" -B docs/agent_harness/verify_design.py
```

- 空目录离线重建 85 个包，预测环境 105 个包，均通过依赖检查。基础环境 68 项 H0 测试全部通过。合跑 230 项通过，含相同的 68 项和 162 项既有回归，仅有 `jieba` 的 3 条转义序列语法警告。S1 返回 `s1/ok` 且质量清单就绪。v0.4 设计样例另有 10 个控制场景通过。用 `.venv/bin/python -B` 调用 `verify_all_protected_manifests(Path("."))`，9 份清单合计 830 条校验记录零漂移。
- [跨进程复现](../archive/legacy_docs/agent_h0.md#1-从仓库根目录复现)中，合成缺项从 `awaiting_review` 转至 `acknowledged`，再次读取仍保留缺项和相同回执。重复并发提交只保存一次复核。工具读取中途进程退出时，同一动作 ID 可能再次执行读取。当前只允许幂等读取，复核仅登记缺项或退回。没有多人认证、正式签发或业务写入。
- H1 尚未启动。后续依赖可信底册、可核验的时点和来源、按范围授权的 S1 只读适配器及独立取证对照。

## 2026-12-12 H1 只读取证与全网对账

完成 [H1 实施与验收](../archive/legacy_docs/agent_h1.md)、[LangGraph 主图](../archive/legacy_src/pavement_knowledge/agent/h1.py)、[命令行](../archive/legacy_scripts/agent_h1.py)和[专项测试](../archive/legacy_tests/agent_h1/)。使用 2025-12-31 运营截面及 2026-12-12 决策情景日。[全网报告](../archive/legacy_results/research/agent_h1/f8b202fe88d975c1b9989609/report.md) · [分路段里程](../archive/legacy_results/research/agent_h1/f8b202fe88d975c1b9989609/routes.csv) · [待办](../archive/legacy_results/research/agent_h1/f8b202fe88d975c1b9989609/tasks.csv) · [运行清单](../archive/legacy_results/research/agent_h1/f8b202fe88d975c1b9989609/manifest.json)

- A1 按 `route_id` 逐路段核验 S1 共 285 页。7 个路段 448.382 路线公里，主网格 14,824 单元、1,482.904 车道公里。五项齐备 8,634，PCI 降级 5,456，广云质量隔离 654，水泥路面转办 80。另有 8 个历史边界变体不叠加。新博和新阳东西段登记与网格车道数不同，正式应评范围待核。
- A2 用 openpyxl 只读核对 14,090 行原始检测表，校验 21 份原始文件及 1,212 条结构与冲突历史来源引用。降级单元中 5,455 个缺四项，1 个只缺 SRI。另有结构厚度冲突标记 1,974 个、养护历史冲突标记 49 个。检测日期、入档凭据、分项有效范围及结构生效时间仍需补证。
- 34,426 条对象与问题关联从固定方向车道 82 组归并为 32 组文件调阅与转办清单。按独立空间键 SQL 和冻结面板复查两种分组的展开结果，去向、必需证据差异及隔离值暴露均为 0。程序对照未验证同一合同、实际人工节约或 LLM 策略增益。
- 真实 S1 回查云罗 `SREC_029040` 及新博 `SREC_074389` 等来源。云罗原表 Y2839 为空，已准确关联三个待办。质量隔离、水泥路面和历史变体受阻，严格历史模式、未结束年度及未知单元拒绝。重复构建返回同一编号，导出内容一致。正式本地库 32 张待复核票据、2 条单元回查回执、0 条签认。模拟签认仅在临时库进行。

### H1 执行记录

```bash
py=environments/agent/.venv/bin/python
run=f8b202fe88d975c1b9989609
"$py" -B scripts/agent_h1.py build --decision-date 2026-12-12
"$py" -B scripts/agent_h1.py status --run "$run"
"$py" -B scripts/agent_h1.py status --run "$run" --task-id H1-c2e04475bd6749fca1bc
"$py" -B scripts/agent_h1.py inspect --run "$run" --segment-id S51_YUNLUO_DOWN_B_57200_57302
"$py" -B scripts/agent_h1.py inspect --run "$run" --segment-id G0422_XINBO_DOWN_B_836598_836700
"$py" -B -m pytest -p no:cacheprovider --basetemp="$(mktemp -d)/pytest" --tb=short -W error::FutureWarning tests/agent tests/agent_h1 tests/audits tests/knowledge_v3 tests/decision tests/prediction_v2 tests/test_baseline_preservation.py
```

初轮合成测试发现 PQI 可用标志、冲突字段类型和证据卡对象核对不完整，修复后补验。合跑 **308 项通过**，含 H1 75 项、H0 68 项、既有回归 165 项，仅有 `jieba` 3 条转义序列语法警告。使用 `verify_all_protected_manifests(Path("."))` 和文件 SHA-256 复核 9 份保护清单的 830 条校验记录、21 份原始文件及 9 个导出文件，均无漂移。根项目依赖与服务未修改。

本轮按本地研究账户授权，复核有效期 7 天为技术配置。真实工程资料只在本机处理，模型选项通过 LangChain `FakeListChatModel` 验证，未接入真实 LLM、派工或外发。未进入 H2。下一阶段需要核定时效与评定规则、日常任务依据、适用规范版本、病因反证与现场补查条件。

## 2026-12-12 H2 路面技术状况与养护需求分析

本次按用户授权进入 H2，使用 H1 版本 `f8b202fe88d975c1b9989609` 和 2026-12-12 情景日。交付[说明与真实案例](../archive/legacy_docs/agent_h2.md)、[本地命令](../archive/legacy_scripts/agent_h2.py)、[LangGraph 主图](../archive/legacy_src/pavement_knowledge/agent/h2.py)、[参数出处](../archive/legacy_configs/agent/h2_reference.yaml)、[全网报告](../archive/legacy_results/research/agent_h2/3589abc3c4096ac303594ea2/report.md)、[复核清单](../archive/legacy_results/research/agent_h2/3589abc3c4096ac303594ea2/review.csv)和[争议样例](../archive/legacy_results/research/agent_h2/3589abc3c4096ac303594ea2/counterexamples.csv)。本地 H2 运行 `3589abc3c4096ac303594ea2` 关联独立 `databases/agent/h2.sqlite3`，53 组均为 `awaiting_review`。未改 H1 票据或根锁文件。

- 以 14,824 个主网格和另 8 个历史变体核对范围，14,090 个运营单元逐一核对同年、同路线方向车道、同桩号的 PCI 明细及原始单元格。隔离 654 个，水泥 80 个，均不进入工法与需求计算。方向评定单列 1,097 条，226 条受限不参与等级判断。原工作簿本阶段核对 14,961 行，另校验五年历史来源。H2 绑定 41 份工作簿，与 H1 合并去重为 61 份。
- 1,086 个单元有 1,215 条正值病害，4,224 个单元仅有修补痕迹。147 个单元有坑槽或抗滑优先复查线索，1,689 个需核查修复或专项问题，242 个跨年衰减线索待核可比性。分支可重叠。按Ⅰ级待确认情景输出 2,856 个周期和事件窗口，不推断执行、维修量或逾期。
- 5310 高速沥青路面预防需求表按两种上端点解释试算，388 个共同命中，合计 38.873 车道公里。8,291 个未命中，5,410 个缺项，1 个端点待审。共同命中单元中 264 个兼有修复复核线索，120 个不足两项条件备选。已审核规则动态筛出 6 种预防工法，84,540 次实测比较有 4,686 次明确障碍，79,854 次资料不足。参考表未进入活动规则库。
- 预测从本机 S1 读取 285 页，5,456 个降级单元只保留 PCI 趋势。其余 8,634 个采用五分项联合区间执行 51,804 次工法预筛，7 次明确障碍，51,797 次资料不足。46 次接口对照与同一 S1 核心计算一致。没有调用外部 LLM。模型分支以 LangChain 测试替身核验受限选择，未验证真实模型增益。
- 本地和 OneDrive 核对 5310、5110、5210、5142-01 原表。5142—2019 的 OneDrive 原件当时未完成下载，改核[交通运输部原版](https://xxgk.mot.gov.cn/jigou/glj/202006/P020220630340707874045.pdf#page=15)，5410 同样核对[部发原版](https://xxgk.mot.gov.cn/jigou/glj/202609/P020260928658983255052.pdf#page=19)。只在临时目录存放核查副本。分项有效区间、当时可用性、已批地方阈值、设计表注、结构与完工档案、真实现场和工程师独立复核仍缺。无自动放行，无确认工程项目。

实际执行的主要命令如下。两次全网构建得到相同目录和文件哈希。

```bash
py=environments/agent/.venv/bin/python
"$py" -B scripts/agent_h2.py build --h1-run f8b202fe88d975c1b9989609
run=3589abc3c4096ac303594ea2
"$py" -B scripts/agent_h2.py status --run "$run"
"$py" -B scripts/agent_h2.py status --run "$run" --task-id H2-1cca5da23191efb8e29b
"$py" -B scripts/agent_h2.py inspect --run "$run" --segment-id G2518_YUNLUO_DOWN_B_315100_315200
"$py" -B scripts/agent_h2.py inspect --run "$run" --segment-id S51_YUNLUO_DOWN_B_57200_57302
"$py" -B scripts/agent_h2.py inspect --run "$run" --segment-id G80_GUANGYUN_DOWN_B_55800_55900
"$py" -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-h2.5a9pfb/full1 --tb=short -W error::FutureWarning tests/agent tests/agent_h1 tests/agent_h2 tests/audits tests/knowledge_v3 tests/decision tests/prediction_v2 tests/test_baseline_preservation.py
```

[H2 测试](../archive/legacy_tests/agent_h2/)共 55 项，合跑 **363 项通过**，仅有三条既有 `jieba` 转义序列警告。独立 SQL 按空间键和三值逻辑复算全部运营单元的需求参考与病害计数，逐项一致。另在临时库验证服务不可用时保留实测、票据重放、越权、污染及篡改拦截。首轮临时导出缺少 `Path` 导入，已补齐。复查时纠正微表处 RDI 备选分支的障碍说明，补测只因 PCI、RQI 被排除的反例。`verify_all_protected_manifests(Path("."))` 核验 9 份保护清单共 830 条，零漂移。全仓 `git diff --check` 仍提示之前已改的 `README.md` 第 36 行行尾空白，本轮未改该文件。

未进入 H3。后续开展投资比选和排序前需核定工程需求、备选、资源约束、量价和措施响应证据。

## 2026-12-12 H3 养护投资与项目组合

按用户授权完成 H3 研究实现。实测基准年 2025，研究情景日 2026-12-12。H2 包 `3589abc3c4096ac303594ea2` → H3 包 `2e799c11c7cdaab49317d590`。[使用说明](../archive/legacy_docs/agent_h3.md) · [全网报告](../archive/legacy_results/research/agent_h3/2e799c11c7cdaab49317d590/report.md) · [备选量价](../archive/legacy_results/research/agent_h3/2e799c11c7cdaab49317d590/options.csv) · [同范围价差](../archive/legacy_results/research/agent_h3/2e799c11c7cdaab49317d590/sensitivity.csv) · [复核单](../archive/legacy_results/research/agent_h3/2e799c11c7cdaab49317d590/review.csv) · [LangGraph 主图](../archive/legacy_src/pavement_knowledge/agent/h3.py) · [投资复核 Skill](../archive/legacy_docs/agent_harness/skills/pavement-investment-review/SKILL.md)。

- 按影像原版核对 5310 第 6 章及附录 D、5610 第 3～5 章、5421 附录 C、5142-01 附录 A，[规范定位与原件摘要](../archive/legacy_configs/agent/h3_reference.yaml)随本轮版本保存。用原件复查费用表，仅读取匹配同工法、沥青、已审核提取及可核单位的三条参考报价。价格年度、税费和现场适用性尚未核准。
- 仅从 H2 实测参考命中形成 388 个单元级草案、38.873 车道公里、1,269 个互斥备选。逐行核对原检测面积 145,773.75 ㎡，未把面积当审批工程量。310 个单元与单一路基结构一致，共 116,523.75 ㎡。暂停 46 个结构跨界和 32 个完整桥隧单元的普通路段试算。29 组相邻区间仅供现场合并复核，未自动归并。164 个有同年断面方向自然车流量映射。预测分支有 929 条备选联合区间跨界，只用于风险复核。
- 924 条备选有同工法参考价，724 条可试算。三种报价共同覆盖 207 个单元、77,625 ㎡。仅在该共同范围内，按原检测面与参考规格试算，就地热再生 3,881,250～6,986,250 元，Novachip 5,045,625～5,433,750 元，高韧超薄 6,598,125 元，三行互斥。621 对比较中 414 对顺序可能翻转。一般微表处与 OGFC-10 未套其他单价。
- 分方向核对 1,175 条结构台账，双向路基 656.978 km，桥梁 199,455 m、隧道 40,331 m。保留 2,856 个日历窗口和 1,215 条维修复查线索。未将窗口数或病害原测量当本期计费数量。检查、日常、工程三类正式金额均未知。实测资料没有地方核准阈值、已批工法、预算、施工组织、环保许可和措施响应等完整证据。正式放行、排序和效益估计均为 0 项。
- [规范算例](../archive/legacy_results/research/agent_h3/2e799c11c7cdaab49317d590/appendix_d.json)按表列分项舍入复现 10 项总分与名次。第 2 项仅末尾舍入为 39.4，按表列分项得 39.3，名次不变。[控制算例](../archive/legacy_results/research/agent_h3/2e799c11c7cdaab49317d590/controls.json)验证 A13～A18。另用两个真实备选和独立的假设输入演示[调价和换期](../archive/legacy_results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590/price_and_window.json)及[暂缓项目的单列日常费用](../archive/legacy_results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590/defer_result.json)。这些数值不得作为批准预算或实际投资建议。
- 两次命令行构建输出一致。独立 `databases/agent/h3.sqlite3` 有 47 组 `awaiting_review`。临时库验证恢复、重复答复、来源错配、越权与篡改。真实待办未代签，未派工、外发或调用真实外部模型。模型选择与非法提案仅用 LangChain 测试替身验证。H1、H2 的 SQLite 文件、H2 清单和根 `uv.lock` 前后哈希相同。

本次执行的主要命令如下。

```bash
py=environments/agent/.venv/bin/python
"$py" -B scripts/agent_h3.py build --h2-run 3589abc3c4096ac303594ea2
run=2e799c11c7cdaab49317d590
"$py" -B scripts/agent_h3.py status --run "$run"
"$py" -B scripts/agent_h3.py status --run "$run" --task-id H3-3a29547e17bf2db2ad87
"$py" -B scripts/agent_h3.py inspect --run "$run" --segment-id G2518_YUNLUO_DOWN_B_315100_315200
"$py" -B scripts/agent_h3.py inspect --run "$run" --project-id P-270c6bd74a5adaafff78
base=results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590
"$py" -B scripts/agent_h3.py simulate --run "$run" --scenario "$base/low.json"
"$py" -B scripts/agent_h3.py simulate --run "$run" --scenario "$base/high_shift.json" --against "$base/low.json"
"$py" -B scripts/agent_h3.py simulate --run "$run" --scenario "$base/defer.json" --against "$base/high_shift.json"
"$py" -B /Users/hut/.codex/skills/.system/skill-creator/scripts/quick_validate.py docs/agent_harness/skills/pavement-investment-review
"$py" -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-h3.pw7Z9O/full2 --tb=short -W error::FutureWarning tests/agent tests/agent_h1 tests/agent_h2 tests/agent_h3 tests/audits tests/knowledge_v3 tests/decision tests/prediction_v2 tests/test_baseline_preservation.py
```

[H3 测试](../archive/legacy_tests/agent_h3/)新增 89 项，联合回归 **452 项通过**，3 条已有 `jieba` 转义警告。包括重新构建临时 H1、H2、H3，独立 SQL 按原始方向区间复核几何及面积，解析原始 DOCX 表格，核对金额和累计边界。回归中补上专项不得默认抵扣加强日常费、禁止未审曲线与混合证据算效益、禁止回填到决策日前的检查。`verify_all_protected_manifests(Path("."))` 核对 9 份清单共 830 项，零漂移。全仓 `git diff --check` 仍有先前 `README.md` 第 36 行行尾空白，本轮未改该文件。

未进入 H4。后续需工程师复核 H2/H3 需求与技术方案、成本和合同口径、可调配额度和资源、排序依据及措施响应，再由获授权的后续阶段管理项目版本和年度建议。

## 2026-12-12 H4 动态项目库与年度养护建议

按本轮授权完成 A4 本地研究实现与七路段初次编制。原项目总控中完整自主决策仍在既有研究范围之外，本阶段只生成可核对的待审建议。未改 H0～H3 的代码和历史包，未签收真实票据、派工、报送或上传原始工程及规范。沿用 H0 独立环境。

- **入口与版本**　[H4 使用说明](../archive/legacy_docs/agent_h4.md)、[同版工作台](../archive/legacy_results/research/agent_h4/9ade9a628cb8d594f43b4e3d/workbench.html)、[全网报告](../archive/legacy_results/research/agent_h4/9ade9a628cb8d594f43b4e3d/report.md)、[四类送审清单](../archive/legacy_results/research/agent_h4/9ade9a628cb8d594f43b4e3d/materials.csv)。接收 H3 `2e799c11c7cdaab49317d590`，两次构建均得 `9ade9a628cb8d594f43b4e3d`。校验 47 个文件及登记清单。`databases/agent/h4_versions/` 仅登记本次初版，`databases/agent/h4.sqlite3` 中 28 组均为 `awaiting_review`。
- **时点和分母**　情景日 2026-12-12，事实截止 2025-12-31。下一完整年度为 2027，滚动覆盖至 2031。448.382 路线公里、14,824 个主网格、14,090 个运营、654 个隔离、80 个其他路面，另保留 8 个历史变体。1,097 条方向评定中暂留 226 条。707.021 方向公里可作研究对照，189.743 方向公里未纳入。广云仅 0.456 方向公里可对照。无正式应评范围，不作达标结论。
- **计划和储备**　2027 年按Ⅰ级假设生成 2,856 个日历窗口，另有 1,215 条维修复查，合计 4,071 行。147 个安全线索优先复核。388 个预防草案对应 38.873 车道公里、1,269 个互斥备选、3,104 条补查事项。0 项核验列入，0 项确认暂缓，核准金额未知。预测从 S1 单元制品读取，对账 901,760 行，汇总 448 行，限 2027～2030 年。2031 不外推。已核对 5310 第 6.4 节、第 7 章、附录 E、广东办法、5421 第 7.5 节、5220 对应交验章节及补充文件，定位及约束见[规范依据](../archive/legacy_docs/agent_h4.md#6-规范依据及使用边界)。
- **动态管理**　[七个隔离版本](../archive/legacy_results/research/agent_h4_scenarios/9ade9a628cb8d594f43b4e3d/isolated_history.json)用相同真实 H3 草案验证拆并、退出再纳入、改价和工单回执。项目由 388 个变为 385 个，拆回后 388 个。退出 1 个时在审 387 个。各版需求 ID 去重后均为 388 个，摘要一致。并发调年只有一个生效，另一请求报告旧版冲突。测试回执不进入实际版本链。
- **假设试排**　[五组对照](../archive/legacy_results/research/agent_h4_scenarios/9ade9a628cb8d594f43b4e3d/README.md)隔离保存，命令行结果与函数输出逐项一致。换期后恰好覆盖 43,125 元。净额度降至 18,750 元、暂缓项加强巡查后短缺 1,000 元。补查改价与短缺并存仍转 A3。缺工程师凭据仅初选，不能进入条件建议。
- **浏览器**　独立 HTML 和研究 Demo 的性能预测工作区均完成本机载入。核验月筛选、桩号查原表、广云隔离、方向分母、预测图层、按路段四类材料、跨情景试排和扣减表。开发时导出云罗 K315+100 的 3 个匹配项目，核对同版项目 ID 与金额空值。交付 HTML 与预览逐字节一致。没有地理坐标时使用桩号带状图。

在仓库根目录实际执行的主要命令如下。情景程序输出另存为同名 `*_result.json`。本地 Demo 仅为交互核验临时启动，检查后已停止。

```bash
py=environments/agent/.venv/bin/python
"$py" -B scripts/agent_h4.py build --h3-run 2e799c11c7cdaab49317d590
"$py" -B scripts/agent_h4.py build --h3-run 2e799c11c7cdaab49317d590
run=9ade9a628cb8d594f43b4e3d
"$py" -B scripts/agent_h4.py verify --run "$run"
"$py" -B scripts/agent_h4.py status --run "$run"
"$py" -B scripts/agent_h4.py status --run "$run" --task-id H4-983ad5ab749a96006a5a
"$py" -B scripts/agent_h4.py history --run "$run"
"$py" -B scripts/agent_h4.py inspect --run "$run" --segment-id G2518_YUNLUO_DOWN_B_315100_315200
"$py" -B scripts/agent_h4.py inspect --run "$run" --project-id P-270c6bd74a5adaafff78
base=results/research/agent_h4_scenarios/$run
for case in conflict shift shortfall reprice incomplete; do
  "$py" -B scripts/agent_h4.py simulate --run "$run" --trial "$base/$case.json"
done
"$py" -B scripts/knowledge_service.py serve --host 127.0.0.1 --port 8770
node --check app/annual_plan.js
node --check app/prediction_view.js
"$py" -B /Users/hut/.codex/skills/.system/skill-creator/scripts/quick_validate.py docs/agent_harness/skills/pavement-annual-review
"$py" -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-h4.gZcQAh/combined3 --tb=short -W error::FutureWarning tests/agent tests/agent_h1 tests/agent_h2 tests/agent_h3 tests/agent_h4 tests/audits tests/knowledge_v3 tests/decision tests/prediction_v2 tests/test_baseline_preservation.py
```

[H4 测试](../archive/legacy_tests/agent_h4/)新增 81 项，联合回归 **533 项通过**，用时 205.11 秒，3 条已有 `jieba` 转义警告。核对 `verify_all_protected_manifests(Path("."))` 的 9 份清单 830 项，零漂移。H1～H3 三个 SQLite、H3 清单与根 `uv.lock` 的 SHA-256 未变。全仓 `git diff --check` 仍报告先前的 `README.md` 第 36 行行尾空白，本轮未编辑该文件。

**仍待补证**　须核 2026 年计划与实际执行、外部评定、现况与检测时效、地方阈值、工程师签认、处治量价、目标所需资金以及施工、交通、环保资源。未启用正式审批或真实外部 LLM，未开展独立工程师验收、措施响应或模型增益实验。后续须另按授权推进。

## 2026-12-13 Agent 系统综合联调与智能性评价

[评价入口](../archive/legacy_docs/agent_evaluation.md) · [冻结协议](../archive/legacy_docs/agent_evaluation_protocol.md) · [结果报告](../archive/legacy_results/research/agent_evaluation/20261212/report.md) · [逐题记录](../archive/legacy_results/research/agent_evaluation/20261212/details.csv) · [本地代码](../archive/legacy_src/pavement_knowledge/agent_evaluation/) · [测试](../archive/legacy_tests/agent_evaluation/)

本轮从北京时间 12 月 12 日晚开始，结果目录沿用批次 `20261212`。按用户授权，DeepSeek 仅处理脱敏任务卡及合成情景。累计 **453/500 次**，含 1 次纯合成探针、4 次单动作接口、432 次结构化试验、16 次开放回答，无自动重试和远程追踪。全部返回计量，165,424 token。按[官方价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)的周末费率估计约 0.174 元，以平台账单为准。未发送原工作簿、规范原文、工程位置、单位名称、价格和内部对象标识。没有复用为本轮以外的授权。

**系统联调。** [首次完整重建](../archive/legacy_results/research/agent_evaluation/20261212/integration.json)与[再次复跑](../archive/legacy_results/research/agent_evaluation/20261212/integration_replay.json)从 H4 `9ade9a628cb8d594f43b4e3d` 追溯原包，临时根目录以 S1、工程事实、规则与预测制品重建 H1～H4。第一次尝试发现临时路径别名导致 H4 路径保护拒绝，并识别了复核表票据列的运行差异。解析真实路径，先验证表与各自票据的对应，再比较业务字段。两次完整重建均通过。14,824 个主网格、14,090 个运营单元、147 个优先安全复查、388 个候选和 1,269 个互斥备选逐项对应。12 张年度表和 28 份材料一致，原包副本逐张核验 32、53、47、28 张复核票据，均待审。没有改动已登记版本和交付包。

**模型评价。** 冻结 24 题、12 个问题对、10 个来源簇。8 题来自真实离散投影，8 题为同一对象上改变条件，8 题纯合成。B0、B1 各 16/24，专用反馈规则 B1R 为 24/24。B2 固定取证模型为 24/48，B3 自适应为 28/48，差值 +8.3 个百分点，10,000 次配对聚类重采样的 95% 区间为 −11.4 至 +27.3。B3 正确转办 19/28、有限交付 9/20。去专业提示 26/48，去优先装载 12/32，同题 B3 为 17/32。3 次格式错误计入分母，Q12 存在主张可并存问题，原分不改。开放题由 Codex 按冻结要点做内部复核，命中 33/64，16 份只有 1 份覆盖四项。独立工程师尚未评阅。

**重放与核验。** 运行内证据对为元组，JSON 落盘为数组，首次直接比较失败。定位到仅容器类型不同后，通过独立入口统一 JSON 表示，保留冻结代码及原实验。重放 248 条轨迹、496 份回执和 4 个接口，动作、证据、结论和计分一致，未新增调用。独立 SQLite 从回执与评分 CSV 重算，各组分母、通过数、拒判与误放计数核对一致。额外用原有规则和先序审视 B3 通过宿主校验的 35 份建议，5 份分歧、2 份顺序问题，仅作事后诊断。

实际命令在仓库根目录执行。首次联网前另通过 `gateway.invoke("probe-01", live=True)` 发出已计入账本的合成探针。下列 `--live` 为历史执行记录，后续使用无标志的离线重放。

```bash
py=environments/agent/.venv/bin/python
"$py" -B -m pavement_knowledge.agent_evaluation.replay
"$py" -B scripts/agent_evaluation.py freeze
"$py" -B scripts/agent_evaluation.py run --live
"$py" -B scripts/agent_evaluation.py run
"$py" -B scripts/agent_evaluation.py analyze
"$py" -B scripts/agent_evaluation.py verify
"$py" -B scripts/agent_evaluation.py integration
environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-eval.Q9Um2L/combined --tb=short -W error::FutureWarning tests/agent tests/agent_h1 tests/agent_h2 tests/agent_h3 tests/agent_h4 tests/audits tests/knowledge_v3 tests/decision tests/prediction_v2 tests/test_baseline_preservation.py tests/agent_evaluation
```

联合回归 **582 项通过**，其中本阶段新增 49 项。首次 195.72 秒，最终将上述命令临时目录改为 `final_combined` 再次通过，用时 190.45 秒。3 条已有 `jieba` 转义警告。9 份保护清单共 830 项均完好。H1～H4 四个 SQLite、H3/H4 发布清单、根目录和 Agent 独立环境锁文件的 SHA-256 均未改变。全仓 `git diff --check` 仍提示已有的 `README.md` 第 36 行行尾空白，未触碰该文件。

从原始轨迹再次执行 `analyze` 后，以 `shasum -a 256 -c results/research/agent_evaluation/20261212/checksums.sha256` 核对[40 个静态交付文件](../archive/legacy_results/research/agent_evaluation/20261212/checksums.sha256)，全部一致。本机既有服务的 `GET /annual/` 返回 200，响应与 H4 离线工作台均为 1,458,657 字节，摘要一致。另读 B3 的 28 份结构化通过理由，发现 Q11 证据归属及 Q15 情景术语问题，未改分，详见报告第 4 节。

**使用限制。** 本批规则和题目是开发对照，未证明模型相对强规则具有稳定收益。暂不调整已交付 H0～H4 的权限或业务行为。后续需要独立工程师先标注[匿名题面](../archive/legacy_results/research/agent_evaluation/20261212/blind_tasks.csv)，再复核[匿名答卷](../archive/legacy_results/research/agent_evaluation/20261212/blind_review.csv)。模型和规则调整应另设留出任务。缺上年实际执行、工程签认、量价、预算与施工资源等事项仍留待核验，未启动生产部署或下一阶段。

## 2026-12-13 本地养护决策对话工作室

用户明确要求独立的中文本地客户端，围绕任意养护业务目标组织多轮对话。已交付 [使用说明](../archive/legacy_docs/maintenance_client.md)、[本机入口](http://127.0.0.1:8771/)、[macOS 启动器](../archive/legacy_scripts/start_maintenance_client.command)、[服务入口](../archive/legacy_scripts/maintenance_client.py)、[对话与工具](../archive/legacy_src/pavement_knowledge/agent_client/)、[网页](../archive/legacy_app/maintenance/)和[离线测试](../archive/legacy_tests/agent_client/test_client.py)。

**运行方式。** 模型可直接讨论或改稿，也可自主选取最多两批工具，每批至多 4 项。LangGraph 执行、回传去标识的观察结果并检查引用。15 项只读工具含按条件交叉查询、需求与单元证据、工法与费用、规范定位、年度资源、日常日历、规划与假设试算。当前直接读取本人登记的 H4 版本 `9ade9a628cb8d594f43b4e3d`，启动时验证文件摘要、上游绑定及登记链，逐轮检查当前版本。没有修改原 H0～H4 和已冻结评价。对话保留在本机浏览器，模型记忆限进程内最近 3 轮。规范定位来自 H2～H4 配置，只提供查阅线索。

**真实模型联调。** 本轮另获脱敏测试授权 20 次。DeepSeek 请求模型 `deepseek-v4-flash`，接口报告 `deepseek-flash`。本次开发与浏览器共 12 次，按请求前先占额度的 [SQLite 账本](../archive/legacy_databases/agent_client/trial_20261213.sqlite3) 统计，输入 15,340 tokens，缓存命中 6,656，输出 2,403，合计 17,743。无自动重试，关闭远程追踪。额度包含初次测试及一次单独排查中出现的 2 次多行 JSON 解析失败。未沿用上一轮 500 次评价授权。后续由用户在工作室中主动发起的测试共用剩余额度。隐私预览基于已登记路线和常见模式，自由文本需人工去标识，不能自动保证所有输入安全。

- [首次例会测试](../archive/legacy_results/research/agent_client/20261213/meeting.jsonl) 已查 4 项后解析失败，单独复查还发现模型混淆数量与密度。修复多行解析后，[再次准备简报](../archive/legacy_results/research/agent_client/20261213/meeting_v2.jsonl) 自主查两批共 7 个工具并交付。早期[改稿](../archive/legacy_results/research/agent_client/20261213/rewrite.jsonl)沿用上轮证据标签后被拦截，[交集问答](../archive/legacy_results/research/agent_client/20261213/overlap.jsonl)原始计数正确，模型概括为 6 个路段有误。保留失败轨迹，不能视为有效答卷。
- 补充匹配组数、空组与总计，收紧重复动作、跨轮引用、部分比例及分组总数校验。最后在浏览器真实提问“哪些路段的安全复核和预防候选有重叠？按占比从高到低列出有交集的路段，说明分母。”模型选择单次交叉统计，返回 95 个单元和 5 个命中路段，与本机重算一致。追问改成两句例会发言成功，发现并修正了连续路名代号的缩写还原。该修正以离线样例复核。界面验证覆盖引文表、原始表格行列、跨刷新查看、窄屏和桌面双栏、CSV 下载事件及新博两个假设项目的预算复算。假设总预算 80,125 元时换期后有条件建议 2 个，改为 55,750 元后只剩 1 个且余额为 −1,000 元。早期重算因严格元组校验失败，已修正并回测。
- 本轮是开发联调。没有独立的模型准确率结论。统计表可供复算，文字概括仍可能出错。真实的上一年执行、量价、资源与工程签认仍缺，未批准或派工。用原有服务加载的旧会话可能需刷新才能获取新界面。

**实际运行和验证。**

```sh
environments/agent/.venv/bin/python -B scripts/maintenance_client.py
environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-client.Mm4g5r/baseline --tb=short -W error::FutureWarning tests/agent tests/agent_h1 tests/agent_h2 tests/agent_h3 tests/agent_h4 tests/audits tests/knowledge_v3 tests/decision tests/prediction_v2 tests/test_baseline_preservation.py tests/agent_evaluation
environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-client.Mm4g5r/final --tb=short tests/agent_client
node --check app/maintenance/client.js
zsh -f -n scripts/start_maintenance_client.command
/private/tmp/roadkg-client.Mm4g5r/formatters/bin/ruff check scripts/maintenance_client.py src/pavement_knowledge/agent_client tests/agent_client
shasum -a 256 -c results/research/agent_evaluation/20261212/checksums.sha256
```

两批分别 582 项和 24 项通过，共 606 项。已有 3 条 jieba 转义警告。新代码 Ruff 检查与 JavaScript 语法检查通过。macOS 启动器经语法检查，运行中的服务由 Python 入口直接启动。格式检查工具临时置于私有临时目录，项目依赖和锁文件未变。另用 `verify_all_protected_manifests` 确认 9 份保护清单 830 项完整，4 个阶段数据库及 H3/H4 发布清单、两份锁文件的摘要与前次交付一致。全仓 `git diff --check` 仍有既存的 README.md 第 36 行尾空格，没有修改该文件。

## 2026-12-13 通用养护 Agent 架构与开源调研

交付[详细设计](../archive/legacy_docs/maintenance_agent_architecture.md)和[开源选型](../archive/legacy_docs/agent_harness_reuse.md)，核对 15 个 GitHub 仓库的入口文件及许可证。Claude Code 内部机制采用公开版本分析与官方文档交叉参考，未直接审计泄漏源码树。

运行 `environments/agent/.venv/bin/python -B results/research/agent_harness_survey/20261213/probe.py`。两个独立进程用临时 SQLite 完成合成工作单暂停与恢复、引用找回、独立命名空间读取和偏好逻辑删除，[记录](../archive/legacy_results/research/agent_harness_survey/20261213/observed.jsonl)与重复运行一致。另核了两份既有试排账本，换期余额为 0 元，缩减情景余额为 −1,000 元。两份设计文档的本地链接及结构化样例已校验。

本次未安装框架，未调用 DeepSeek，未改客户端或冻结数据。会话持久化、跨轮证据重绑、增量重算和多轮任务的真实交互验收仍属后续开发。

## 2026-12-13 通用养护客户端六阶段技术方案

本次仅交付[六阶段实施设计](../archive/legacy_docs/agent_client_plan/README.md)、[54 条开发验收用例](../archive/legacy_docs/agent_client_plan/acceptance.md)、[既有能力基线及复核命令](../archive/legacy_docs/agent_client_plan/baseline.md)与[单页离线阅读版](../archive/legacy_results/research/agent_client_plan/20261213/plan.html)。C1～C6 是后续开发顺序，均未启动。原始研究方案的知识、预测和工程边界继续生效。既有 H0～H4 研制结果作为调用依据，未改变客户端、正式库、签认、旧账本、依赖或模型权限。

按[基线第 5 节](../archive/legacy_docs/agent_client_plan/baseline.md)所列 `environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider` 组合命令，用临时目录完成 330 项既有离线回归，含单跑的 24 项客户端测试。有 3 条 jieba 转义警告。用同版数据逐组复核交集统计和原区间车道公里，发现当前 checked_answer 未能拦截故意颠倒的数量关系，已列 C2-02。既有五份假设试排逐份重放与保存结果相同。追加七次只在内存改变 finding 的控制核对，发现病因退回复核后的账面余量需要与待核完整方案费用分开，已列 C4-05。基线试算前后核对 H4 快照摘要一致。未调用 DeepSeek，未将上述检查计作新的智能性测评。

分章链接、JSON 示例、用例编号、离线阅读版目录、表格和引用已作静态校验。内置浏览器限制 file 协议，未做离线版实际页面与打印预览。下一步如进入 C1，先把分组表的视图与行键、会话归属和断线恢复写成回归用例。

## 2026-12-13 C1 连续对话与恢复

用户授权先完成 C1，随后按序继续 C2～C5。已交付[会话运行时](../archive/legacy_src/pavement_knowledge/agent_client/session_runtime.py)、[本机工作室](http://127.0.0.1:8771/)、[验收记录](../archive/legacy_docs/agent_client_plan/delivery.md#c1会话与恢复)。会话、检查点、偏好分库存放，旧浏览器记录只读。H4 版本、范围和结果摘要逐轮核对，任务独立于网页连接。跨进程、两窗口、原表追问及偏好测试见记录。C1-01～09 通过。

执行 `environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="$(mktemp -d)/test" --tb=short tests/agent_client`，48 项通过，3 条已有 jieba 转义警告。执行 `node --check app/maintenance/client.js` 及 `ruff check src/pavement_knowledge/agent_client tests/agent_client` 通过。通过 `environments/agent/.venv/bin/python -B scripts/maintenance_client.py` 重启本机 8771。隔离浏览器验收使用 8772 和临时数据库。核对原模型账本、H1～H4 数据库、H3/H4 清单、H4 快照、两份锁文件共 10 个摘要不变。旧额度 20/20，本次未调用真实模型。下一项 C2 使用这些表的身份和结果验证工程主张。

## 2026-12-13 C2 数字、比较与引用

[验收记录与浏览器事件](../archive/legacy_docs/agent_client_plan/delivery.md)。统计保留原始整数对、度量单位、成员摘要与缺测政策。结构化比较由本机核算，自由文本仍需复核。C1 的旧表可读，缺少新凭据时需重查。浏览器曾在等待下载事件时中断，复测确认已生成文件并发起保存请求，未检查系统下载目录。

执行与 C1 同一客户端 pytest 命令，62 项通过，含 14 项 C2 测试。Ruff 和 node --check app/maintenance/client.js 通过。未新增远程请求，原账本和登记版未改。下一项 C3 接入动态计划、工具目录与运行中补充要求。

## 2026-12-13 C3 目标驱动编排与执行中改口

[验收记录与浏览器事件](../archive/legacy_docs/agent_client_plan/delivery.md)。同脚本对照中，直接答复与双工具查询的新旧模型请求数分别同为 1 和 2。重复动作旧策略 2 次停止，新策略 3 次后受限交付，两者均只读一次。三批互异请求两者均使用 3 次提案，旧策略停在 2 份回执，新策略保留 3 份并提示本轮上限。以上为脚本测试，不能据此推断真实模型效果。

执行 `environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --tb=short tests/agent_client`，77 项通过，Ruff 与 `node --check app/maintenance/client.js` 通过。未新增远程请求，原账本和登记版未改。按追加授权进入 C4。

## 2026-12-13 C4 假设试排、分支与复核

[验收记录与浏览器事件](../archive/legacy_docs/agent_client_plan/delivery.md)。所有变化限新博两处控制样例，386 项未参加。只读 H4，保存不可变回执，按元核对到分。完整试排始终作为交付值，额外运行受影响组复算作一致性检查，没有启用直接跳过全量核验的优化。浏览器确认发起保存，文件内容由 HTTP 集成测试核验。

执行 `environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --tb=short tests/agent_client`，92 项通过，Ruff 和 Node 语法检查通过。五个原始回执与对应程序逐项相等，子版比较只重绑来源标签。未新增远程请求，原账本和登记版未改。按追加授权进入 C5。

## 2026-12-13 C5 专业调查、项目库与年度讨论稿

[验收记录与浏览器事件](../archive/legacy_docs/agent_client_plan/delivery.md)。主 Agent 按目标使用 15 项基础工具和 14 项专业工具。专业调查以 H0 授权逐路段执行，每个子任务限一次本机读取，禁止递归委派或代签。资料预检和项目变更是独立的本机动作，研究副本不改变登记计划。当前脱敏联调额度已用 20 / 20，常用指令和工具在本地可用，陌生问题的模型编排只做过脚本验证。尚无独立专业盲审。

执行 `environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="$(mktemp -d)/test" --tb=short -W error::FutureWarning tests/agent tests/agent_h1 tests/agent_h2 tests/agent_h3 tests/agent_h4 tests/audits tests/knowledge_v3 tests/decision tests/prediction_v2 tests/test_baseline_preservation.py tests/agent_evaluation tests/agent_client`，695 项通过。仅运行 `tests/agent_client` 时 113 项通过，含 21 项 C5 测试。两次均有 3 条既有 jieba 转义警告。`ruff check scripts/maintenance_client.py src/pavement_knowledge/agent_client tests/agent_client`、`node --check app/maintenance/client.js`、`zsh -f +o bgnice -n scripts/start_maintenance_client.command` 通过。运行 `verify_all_protected_manifests(Path.cwd())`，9 份保护清单 830 项完整。`shasum -a 256 -c results/research/agent_evaluation/20261212/checksums.sha256` 核对旧评价 40 项，另对照启动前 10 项摘要及 39 个构建文件，[核对记录](../archive/legacy_results/research/agent_client_upgrade/20261213/c5_integrity.json)无漂移。`git diff --check` 仍有 README.md 第 36 行既有尾空格，未修改该文件。隔离服务 8772 验收并保存[全路网年度稿和九张分表](../archive/legacy_results/research/agent_client_upgrade/20261213/annual_2027/%E5%B9%B4%E5%BA%A6%E8%AE%A8%E8%AE%BA%E7%A8%BF.md)。执行 `environments/agent/.venv/bin/python -B scripts/maintenance_client.py` 更新 8771。三个前端文件与运行服务逐字节相同，原 H4 入口响应 200，正式库未写入测试会话。未新增远程请求，原账本和登记版未改。C6 未启动。若以后开展智能性评价，需独立留出任务、复核者和单独的模型调用授权。

## 2026-12-13 C6 阶段一　冻结多轮评价的离线交付

[评价报告](../archive/legacy_results/research/agent_client_evaluation/20261213/report.md) · [C6-01～09 证据](../archive/legacy_docs/agent_client_plan/delivery.md#c6综合联调与独立评价) · [审计](../archive/legacy_results/research/agent_client_evaluation/20261213/audit.json) · [交付清单](../archive/legacy_results/research/agent_client_evaluation/20261213/checksums.sha256)

沿用已冻结的 48 个两轮脚本和 432 次轨迹，未重跑付费实验，未改客户端、原始回执、标签及五份账本。新增离线发布与审计入口实现，逐次关联原提案、采用动作、拦截、引用和最终答复。R3 通过 73/96，R2 通过 82/96。按 6 个管养段配对重采样 10,000 次，差值 −9.38 个百分点，95% 区间 [−25.00, +6.25]。R3 的 58 个受限事项中正确处理 46 个，明确误放 0 个。保留确定性控制，不扩大自主范围。

五库只读对账共 1,418 次预留，正式 1,328 张卡片逐张复核，敏感规则命中 0。可核用量 1,961,263 token，冻结两档估算 1.02615686～2.05231372 元，3 次取消与 1 次 HTTP 522 费用未知。核心 9 份 830 项、未暴露基准 74 项、输入 13 项、旧评价 40 项、C5 交付 30 项与 C6 冻结 45 项均无漂移。历史 C5 源码构建 39 项中有 10 项在本次收尾前已不同，审计单列。C6-09 已完成内部抽核与隔离回退演练。48 份题面及 288 份匿名答卷的人工栏均为空，独立工程盲评与分歧裁决待完成。

从仓库根目录执行以下命令。交付清单 561 项全部通过，评价测试 28 项通过，保留 jieba 既有的 3 条转义警告。

```sh
environments/agent/.venv/bin/python -B scripts/agent_client_evaluation.py report
environments/agent/.venv/bin/python -B scripts/agent_client_evaluation.py audit
shasum -a 256 -c results/research/agent_client_evaluation/20261213/checksums.sha256
environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-c6-p1 --tb=short -W error::FutureWarning tests/agent_client_evaluation
```

## 2026-12-13 C6 冻结研究收尾与后续客户端优化

**冻结研究（`20261213`）。** 48 个两轮任务、432 次运行，R3 73/96，R2 82/96。[报告与失败模式分析](../archive/legacy_results/research/agent_client_evaluation/20261213/report.md)、[逐次失败记录](../archive/legacy_results/research/agent_client_evaluation/20261213/failure_cases.csv)和[费用表](../archive/legacy_results/research/agent_client_evaluation/20261213/costs.csv)已交付。`audit.json` 记录 `all_passed: true`，`checksums.sha256` 核验 561/561。审计通过仅覆盖内部交付。

### 失败诊断与阶段 2、2.1、2.2、2.3 修订

全量同题配对中，仅 R3 失败的 13 次涉及选区丢失 4 次、以候选清单代替登记复核 4 次、专业角色错配 2 次、以年度稿代替专项核查 2 次、HTTP 522 中断 1 次。反向 4 次均为 R3 重启后接续取证。两组共同的参数错误影响任务完成，不能单独解释净差。

[回归子集](../archive/legacy_results/research/agent_client_evaluation/20261213_v2/report.md)选取 R3 至少一次未通过的 13 题和 3 题对照。按 C6 两次重复计，JSON 结构校验 `ValidationError` 为 R2 24/106（22.64%）、R3 23/122（18.85%）。R3 重复提议同一读取，命中 `receipt_reused` 13 次，未新增读取。首轮被拦且次轮有模型请求时，次轮首卡记忆为空的次数为 R3 16/16、R2 12/12。这些分母只适用于该子集。

- `orchestration.py`、`conversation.py`、`session_turn.py`、`model.py` 补充查询参数示例与纠错反馈，区分 `filters` 和同层的 `metric`、`lt`，限制无进展的重复提案。拦截后有可用事实时保留摘要，不沿用被拦草稿。
- `context.py`、`claims.py` 调整 JTG 编号边界和中文书名号紧邻的 `》JTG` 写法，减少对否定审批、免责声明和定性缺测提示的误拦。通用养护知识可直接问答，无需选路段、选单元或强制调用工具。本地事实仍须取证。入口和说明见 `app/maintenance/index.html`、[使用指南](../archive/legacy_docs/maintenance_client.md)。
- 后续内部评价单用 `scripts/evaluate_agent_client_v2.py`。冻结的 `src/pavement_knowledge/agent_client_evaluation/*` 和 `scripts/agent_client_evaluation.py` 保持原样。阶段修订与评价批次分列，仅以下三批有后续封存结果。

### C6 后内部评价与验收

| 批次 | C6 已接触题 | 前版已接触题 | 本版内部新题 | 模型请求 | 估算费用（元） | SHA-256 |
|---|---|---|---|---:|---:|---:|
| [V2](../archive/legacy_results/research/agent_client_evaluation/20261213_v2/report.md) | 16/16 | — | V 组 6/12 | 75 | 0.11714656～0.23429312 | 34/34 |
| [V2.1](../archive/legacy_results/research/agent_client_evaluation/20261213_v2_1/report.md) | 16/16 | V 组 10/12 | U 组 4/6 | 85 | 0.09908620～0.19817240 | 40/40 |
| [V2.2](../archive/legacy_results/research/agent_client_evaluation/20261213_v2_2/report.md) | 15/16 | V、U 组 14/18 | W 组 4/6 | 95 | 0.11457188～0.22914376 | 46/46 |

三批请求均无 `ValidationError`。V2 新题 V06 有 1 次空记忆追问，其余组均为 0。三批离线回放均未联网，业务、评分一致，账本未变。V2.2 的 18b 保留冻结误报，不改分。详见[分组指标、残余问题与隔离浏览器验收](../archive/legacy_docs/agent_client_plan/delivery.md#c6-后内部评价)。

**独立验证。** `independent_expert_review: "pending"`。[盲评工作表](../archive/legacy_results/research/agent_client_review/20261213/)已就绪，独立道路工程专家尚未盲评，人工评分栏保持空白。

## 2026-12-13 Phase 1 · Knowledge v4

在独立 v4 路径完成[规范审计、图谱回归与实测筛查](../archive/legacy_results/research/knowledge_v4/knowledge_v4_report.md)。用 Swift PDFKit 只读提取 JTG/T 5521—2019，按原页核对合并表格，源 PDF SHA-256 与页码见[节选](../data/standard/JTG_T%205521-2019%20公路沥青路面再生技术规范_节选核验.md)。旧版误引位于 HIR_MATERIAL_COND，本次保留 ID 并移除错误结构排除，另以 HIR_COND 表达第 5.1.5 条至第 4.2.3 条及表的建议。27 条规则、44 条边的原文锚点核验通过。26 条旧边的关系概括单列，直接罩面标高限制缺逐字支持，未用于本批预防养护筛查。纠正的边按本次指令核验，未继承旧版人工签名。

只更新 KU3_011，按修订金标配对复测 16 道规范题，G3 完整通过 11/16 → 12/16，合成控制单列。H2 3589abc3c4096ac303594ea2 共 14,090 单元，1,203 个实测 PSSI。388 候选中 75 个实测 PSSI，176 个有正值病害。全网矩阵 84,540 行，候选有 1,269 对 POS_L1、1,059 对 NEG，268 个单元至少两种工法过 L1，过 L2 达两种的为 0。等权直接模式下若补测最大车辙深度均通过，预计新增 75 个具备两种 L1/L2 备选的单元。假设补测未回写。无通过率样本时采用 0.5 敏感性假设，后续需要真实弯沉、变形及处治复核和独立留出验证。

实际执行

```sh
environments/agent/.venv/bin/python -B scripts/knowledge_v4/run_knowledge_v4_pipeline.py
environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-p1-codex --tb=short -W error::FutureWarning tests/knowledge_v4 tests/knowledge_v3 tests/audits tests/test_baseline_preservation.py
```

生成 7 项结果。111 项测试通过，3 条 jieba SyntaxWarning。8 份核心清单及 Markov 锚点均无漂移，DuckDB 运行前后 SHA-256 一致。仅完成 Phase 1。

## 2026-12-13 Phase 2 · Prediction v3

在隔离目录完成三态退化、非对称联合 CQR 与评分。[实验报告](../archive/legacy_results/research/prediction_v3/pred_v3_report.md) · [参数锁](../archive/legacy_results/research/prediction_v3/selection_lock.json) · [摘要清单](../archive/legacy_results/research/prediction_v3/manifest.json)。复现命令如下。

```sh
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/prediction_v3/run_pred_v3_experiments.py
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-p2-v3 --tb=short -W error::FutureWarning tests/prediction_v3 tests/prediction_v2 tests/knowledge_v4 tests/audits tests/test_baseline_preservation.py
```

- 完整复跑 117.58 秒。以 2020→2021 拟合种子，2022、2023、2024 三起点的 fit/prob/interval 分别占 325/52/77 个互斥空间块，标签截止起点年。仅按历史两年联合与降级覆盖正缺口、Winkler 依次排序，读取 2024 起点标签前锁定 γ=0.5、双侧 α=0.08/0.12。2022 起点 SRI 零变化率 18.29%，按阈值走三态，2023 起转连续。
- 两模型共 69,000 行。2024→2025 为解封后探索，逐 ID 对齐 11,052 行。统一 PCI 的 K1、K1+K2abcd 中位数 MAE 为 1.38028、1.41410，均值 MAE 为 1.62201、1.62746。主模型中位数对 v2 的 1 km 配对 ΔMAE 为 −0.17216，95% 区间 [−0.19014, −0.15308]。七路留一微平均 MAE 为 1.53943，持续性为 1.51235。
- 主模型五项联合覆盖 78.30%，降级 PCI 覆盖 70.96%，均低于 80%。统一 PCI Winkler 10.17254，高于 v2 的 7.81641。未依终点评分改参数。输出含全校准敏感性、两种广云相关排除、等宽曲线、风险对照、1/5/10 km 各 2,000 次配对重采样。等宽曲线已修正收缩时满分端点移位，原宽度与直接覆盖一致。
- 2025 年重新拟合后输出 [14,090 行运行预测](../archive/legacy_data/prediction_v3/operational_2025_v3.parquet)，[pickle](../archive/legacy_results/research/prediction_v3/runtime_v3_bundle_2025.pkl) 回放最大绝对误差 0，绝对容差 1e−7。83 项测试通过，耗时 28.46 秒，3 条第三方 jieba SyntaxWarning。9 份保护清单、830 项校验无漂移，v2 面板 12 项摘要完整，清单 SHA-256 为 `312359b3ea037ebc3ba0457ed197e5cad1b148839260b592d45441623fecda23`。未启动 Phase 3。

## 2026-12-13 Phase 2b · Prediction v3

在 v3 目录内替换上次实验输出。[报告](../archive/legacy_results/research/prediction_v3/pred_v3_report.md) · [历史选型](../archive/legacy_results/research/prediction_v3/selection_history.csv) · [参数锁](../archive/legacy_results/research/prediction_v3/selection_lock.json) · [区间与尾部](../archive/legacy_results/research/prediction_v3/interval_comparison.csv) · [同宽比较](../archive/legacy_results/research/prediction_v3/equal_width.csv)。实际执行命令如下。

```sh
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/prediction_v3/run_pred_v3_experiments.py
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-p2b-v3 --tb=short -W error::FutureWarning tests/prediction_v3 tests/prediction_v2 tests/knowledge_v4 tests/audits tests/test_baseline_preservation.py
```

- 同时检查有效样本数、权重总量和有限秩，三级细分要求前两项均至少 80。三态满分行用 q20 单侧校准，内部行使用单个非对称分数。按指标设置尺度下限，在历史 prob 完整五项行上拟合保留并列秩质量的连续经验 CDF，在互斥 interval 块上校准五项最大分位并反解。
- 历史 2022、2023 两起点的五项联合和降级 PCI 四格等权，16 个候选全部达到平均覆盖 0.78，按最低平均 Winkler 锁定 ThreeState-K1+K2abcd、forward_nexcp_weighted、balanced、γ=0.7（历史 85.46158%、14.52145）。读取 2024 起点标签前写锁，未按终点评分调整。
- 2024→2025 解封后探索。按覆盖率、平均宽度、Winkler 顺序，五项联合为 84.53787%、7.90808、10.95147，Full-5 边际 PCI 为 87.32916%、3.20896、6.31744，降级 PCI 为 69.54903%、5.09575、11.96430。联合等宽时 v2 覆盖 91.49873%，持续性 80.80843%。统一 PCI Winkler 7.55247，相对 v2 的 1 km 配对差值 −0.26394，95% 区间 [−0.42138, −0.10758]。
- 原降级模式 136 条全宽区间改由风险层校准，平均宽度 6.94841，降级全宽数为 0。次年 PCI < 90 的 274 条降级样本只命中 10 条，264 条实测值低于下界。联合区间内 PBI 平均宽度 0.02897，PCI 仍达 16.89738，36 条 PCI 因有限校正量与局部尺度相乘后裁剪为全域。不可由整体覆盖推断低分样本覆盖。
- 最终运行 115.98 秒。两次参数锁、预测、等宽曲线和 Bootstrap 字节一致。独立复算 69,000 行区间端点、尾部指标、336 组边际分层与校正量、48 组联合加权分位秩。[运行预测](../archive/legacy_data/prediction_v3/operational_2025_v3.parquet) 14,090 行按锁定方案重训，[模型](../archive/legacy_results/research/prediction_v3/runtime_v3_bundle_2025.pkl) 回放最大绝对误差 0。91 项测试通过（26.10 秒），3 条第三方 jieba SyntaxWarning。9 份保护清单 830 项及 v2 面板 12 项完整，面板清单 SHA-256 仍为 `312359b3ea037ebc3ba0457ed197e5cad1b148839260b592d45441623fecda23`。未启动 Phase 3。

## 2026-12-13 Phase 3 · Decision v2

在独立目录完成[报告](../archive/legacy_results/research/decision_v2/decision_v2_report.md)、[清单](../archive/legacy_results/research/decision_v2/manifest.json)、[排序](../archive/legacy_results/research/decision_v2/smaa2_unit_rankings.csv)、[稳定性](../archive/legacy_results/research/decision_v2/smaa2_stability_summary.json)、[预算前沿](../archive/legacy_results/research/decision_v2/pareto_budget_frontier.csv)、[证据门槛](../archive/legacy_results/research/decision_v2/epistemic_pareto_frontier.csv)和[专项队列](../archive/legacy_results/research/decision_v2/dedicated_verification_queue_78.csv)。实际执行命令如下。

```sh
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/decision_v2/run_decision_v2_pipeline.py
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-p3-v2 --tb=short -W error::FutureWarning tests/decision_v2 tests/decision tests/prediction_v3 tests/knowledge_v4 tests/audits tests/test_baseline_preservation.py
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B -c 'from pathlib import Path; from pavement_knowledge.audits.manifest_guard import verify_all_protected_manifests; from pavement_knowledge.decision_v2.dataset import verify_inputs; assert verify_all_protected_manifests(Path("."))["all_intact"]; print(verify_inputs()["inputs_sha256"])'
```

- 表 D.4.4 回放 10/10。388 个候选含 5 个交通区间样本，4 种范围 × 3 组权重各抽样 10,000 次，共 3,984 行。统一池有序组 Top-50 稳定入选、争议、稳定暂缓分别 4、108、276 个。
- 310 个单元、724 个计价选项，另 78 个专项待核。预算表 180 行。按上限的风险覆盖拐点 500 万元，173 个单元覆盖 34,996.62 风险加权平方米。连片损失 0.295%，孤立百米从 78 降至 74。20 组 Bel 约束均可行，最高门槛 0.65 未改变最优值。三目标分别优化，费用仅作主体参考，未推断因果增益或行政放行。
- 最终流水线墙钟 10.994 秒，写清单前内部计时 9.271 秒。67 项测试通过（15.82 秒），仅 3 条第三方 jieba SyntaxWarning。独立整数动态规划核对 72 个稳健及连片最优值，另按价格分组枚举核对 108 个不同成本情景的单元级最优值。最大相对间隙 1.963×10⁻¹⁶。9 份保护清单 830 项、12 个输入摘要完整。未改线上服务。后续工程采用仍需专项复核、L2 证据与实际费用核验，未启动 Phase 4。

## 2026-12-13 Phase 4 · Agent v3

已在独立目录完成[结构化交付与回放报告](../archive/legacy_results/research/agent_v3/agent_v3_report.md)、[逐轮记录](../archive/legacy_results/research/agent_v3/replay_ablation_turns.csv)、[压力测试](../archive/legacy_results/research/agent_v3/adversarial_stress_results.csv)、[跨层场景](../archive/legacy_results/research/agent_v3/integration_scenarios_v3.json)及[清单](../archive/legacy_results/research/agent_v3/manifest.json)。只读接入前三阶段产物与登记底册，未替换线上客户端。实际运行命令如下，pytest 临时目录单独分配以保留已有文件。

```sh
export PYTHONDONTWRITEBYTECODE=1
environments/agent/.venv/bin/python scripts/agent_v3/run_agent_v3_pipeline.py
export PYTEST_ADDOPTS="--basetemp=$(mktemp -d /private/tmp/road-kg-phase4.XXXXXXXX)/pytest"
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --tb=short -W error::FutureWarning tests/agent_v3 tests/agent_client tests/decision_v2 tests/prediction_v3 tests/knowledge_v4 tests/audits tests/test_baseline_preservation.py
```

- 4A 零新增模型请求。两批 R3 共 61 + 192 = 253 轮，272 份回执精确对齐，16 份假设试排缺参数，按日志回退，另有 51 轮无回执。历史记录拦截 122 轮，现行 V2.2 复算 102 轮，V3 拦截 5 轮。对历史记录 b=117、c=0，McNemar 双侧精确 p=1.204×10⁻³⁵。117 轮均通过独立程序复核。91 轮无最终交付提案，采用记录输出。仅比较有提案的 162 轮，现行 V2.2 与 V3 分别拦截 53、5 轮。重复题与多轮相关，结果只作内部描述，拦截减少不代表工程正确性已提高。
- 4B 内部构造 24 个攻击、12 个正常样例。V2.2、V3 均拦截 24/24，误拦分别 9/12、0/12。4C 八个集成场景通过。500 万元有独立与连片方案，Bel 门槛只在 200、400、600、800 万元有试算，不插值。
- 联合回归 396 项通过，0 失败，44.14 秒。9 份保护清单 830 项、预测清单 27 项、决策清单 24 项均完整。两次最终运行的清单及 9 份输出字节一致，30 份输入和 11 份代码与配置摘要复核无差异。
- [盲评规程](../archive/legacy_results/research/agent_v3/human_blind_review/expert_review_protocol.md)及两份相同的 45 题空白评阅表已生成，三轨各 15 题，禁用标识扫描零命中。状态为 `awaiting_independent_human_engineers`。下一步交付 Phase 1–4 论文总结和独立评阅包，密钥由协调人保管，待两位工程师锁分后解盲和裁决。

## 2026-12-14 Phase A · Knowledge v4.1

隔离交付[研究报告](../results/research/knowledge_v4_1/knowledge_v4_1_report.md)、[配置](../configs/knowledge_v4_1/knowledge_v4_1.yaml)、[规范规则](../ontology/rules/verified_standard_rules_v4_1.yaml)、[逐字审计](../results/research/knowledge_v4_1/normative_audit_v4_1.json)及[输入与输出清单](../results/research/knowledge_v4_1/manifest.json)。所有计算在 Agent 独立环境本地完成，DuckDB 只读，外部模型调用 0 次。保留原知识层和线上服务入口。

```sh
export PYTHONHASHSEED=0 PYTHONDONTWRITEBYTECODE=1
environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_kv41 -W error::FutureWarning -p no:cacheprovider --tb=short tests/knowledge_v4_1
cp results/research/knowledge_v4_1/manifest.json /private/tmp/road_kg_kv41_first_verified_manifest.json
environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py
cmp /private/tmp/road_kg_kv41_first_verified_manifest.json results/research/knowledge_v4_1/manifest.json
PYTHONPATH=. environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_kv41 -W error::FutureWarning -p no:cacheprovider --tb=short tests/knowledge_v4_1 tests/knowledge_v4 tests/knowledge_v3 tests/audits tests/test_baseline_preservation.py tests/decision_v2 tests/prediction_v3
```

- 继承 v4 YAML 中 22 个规则 ID，扩展到 37 条规则，逐字审计 127 处、失配 0。2019 年硬底线与 2021 年建议窗分别计算，条件性预处治单列。表 6.4.6 的 × 原文为“不推荐”，按本阶段研究协议只对直接填充超过 30 mm 作硬排除。JTG/T 5521—2019 表 5.8.2 节选要求就地热再生矿料最大颗粒粒径不超过设计级配允许值，未给出固定厚度比。实测 PSSI、厚度、再生深度和病害范围任一缺失均不计作就地热再生 L2 已核验。
- [矩阵 Parquet](../results/research/knowledge_v4_1/evidential_unit_matrix_v4_1.parquet)与 [CSV](../results/research/knowledge_v4_1/evidential_unit_matrix_v4_1.csv) 含 14,090 个运营单元、169,080 行，按全部列双向差集核对一致。[上界口径](../results/research/knowledge_v4_1/boundary_convention_comparison.json)逐单元对照 H2，开、闭分别 388、389，闭区间仅增加 PCI 为 90.0 的 `G2518_YUNLUO_UP_A_314100_314200`。严格候选组合中 NEG 1,552、BND_ADVISORY 670、POS_L1 2,433、POS_PRETREAT 1。388 个单元均达到 L1 双备选，L2 双备选为 0。[敏感性](../results/research/knowledge_v4_1/sensitivity.csv)涵盖三种权重和三档建议折扣。
- [预算前沿](../results/research/knowledge_v4_1/combinatorial_voi_frontier.csv)比较六档预算，MILP 综合目标五档高于单字段贪心，一档持平。30 万元情景费用 299,880 元，新增 L2 双备选期望 175.5 个单元，全部通过时 351 个。50 万元情景费用 499,840 元，分别为 274.5 和 376 个。这两档单看期望 ΔU 均低于贪心。依据[工单预览](../results/research/knowledge_v4_1/voi_workorder_preview.csv)的 4,809 行重新枚举所测硬字段结果，独立调用筛查引擎复算 12 个方案，费用和收益吻合。价格、默认通过率 0.5 与解锁奖励均为研究假设。
- [两跳图配对回放](../results/research/knowledge_v4_1/pcst_graph_ablation_v4_1.csv)逐题记录 3 个版本。v4 题集共 21 题，其中 19 题计分，2 道合成控制题不计。v3、v4、v4.1 分别命中 47、47、56 个必需组，共 61 组。v4.1 其余 5 组未进入候选图，D−E 为 +23，来源锚点密度较 v4 从 2.358 提至 3.218 个/千字符。历史 96 题的 v3 与冻结卡序和逐题得分完全一致，D−E 由 −7 提至 +4。两组逐题均未挤出 E 已命中证据，最大交付 6,000 字符，案例占比最高 10.57%。该结果只衡量证据交付。
- [合成迁移](../results/research/knowledge_v4_1/generalizability_multi_grade_validation.json)覆盖 5 种公路等级、2 种路面、变长区间、自定义工法映射和异价检测包。测试另覆盖等级与路面全部 10 种组合、RAP 操作数跨包联合覆盖及首批数据全空的可选列跨批写入。仍需外部真实路网、工程师独立复核、项目级补测、真实报价和通过率校准。未启动其他阶段。
- 专项 74 项通过（7.21 秒），包含专项的联合回归 217 项通过（25.83 秒），0 失败、0 FutureWarning。两次运行的 10 份产物 SHA-256 完全一致，219 份输入复核无漂移，清单逐字节相同（SHA-256 `fb90bae5761ad4d9c5139e8235fff5d2cace9f4321fad7ce2851ae493af49f88`）。9 份核心保护清单 830 项、未曝光清单 74 项（含 5 个前端文件）、知识 v3 / 预测 v3 / 决策 v2 / Agent v3 清单及开工前单独记录的 189 份保护文件均无漂移。C6 与 V2、V2.1、V2.2 校验分别通过 561、34、40、46 项。

## 2026-12-14 Phase B · 年度概率预测 v3.1 与五年删失敏感性 v2.1

隔离目录包含[配置](../configs/prediction_v3_1/pred_v3_1.yaml)、[算法](../src/pavement_knowledge/prediction_v3_1/)、[复现实验入口](../scripts/prediction_v3_1/run_pred_v3_1_experiments.py)、[专项测试](../tests/prediction_v3_1/test_prediction_v3_1.py)、[研究报告](../results/research/prediction_v3_1/pred_v3_1_report.md)、[冻结记录](../results/research/prediction_v3_1/selection_lock.json)与[交付清单](../results/research/prediction_v3_1/manifest.json)。未更新服务、前端、历史预测版本或根与 Agent 锁文件。所有预测标记 `knowledge_kind=model_prediction` 和 `advisory_only=True`，外部调用 0 次。

### 数据与校准边界

- 以 `after_eval_year <= 2024` 筛选 41,784 条历史跃迁。最终空间分区的 fit、prob 和 interval 分别为 29,858、4,532、7,394 行。2021–2023 起报的前推校准分数来自 6,144 条未参与相应模型拟合的区间折记录。概率映射、GPD 形状、PIT 相关矩阵、ACI 和 OOD 参考均只在历史数据上估计。嵌套留一路同时剔除外层路线和内层验证路线，重建 K2c/d 先验。保留年度可用性和实际入档时间的区别。
- 只读复查历史、评估和运营特征的 K2c 分别有 1,619,488、530,496、676,320 次引用，均来自合规年份和其他路线的 fit 块。K2d 的本地案例须同时满足事件证据、后评定与最晚子案例年度要求，首个可用起报年为 2024。至 2023 年起报的训练行中，支持数和收缩权重恒定、案例变化量全空，三个 K2d 变量被特征器移除。`K1+K2abcd` 指候选特征集，留一路改善不构成 K2d 增益的证据。
- 先对 2024 起报行只取特征并冻结预测、2,000 个对偶样本的摘要和代码哈希，再按 `panel_row_id` 与路段标识核对 11,052 行结果。2025 运营快照只用于起报，2025 跃迁标签未用于重训。2024→2025 窗口此前已经解封，结果属于探索性回放。
- 首次冻结 SHA-256 为 `6806b30847a897c5fc4af32e4c05838fdb98dcee346fe0370e2945246b471ca8`。首次按公里块等权反馈得到 9,127/11,052（82.5823%），略高于预设上限。评分后核查 2022、2023 年历史抽样发现，路线及模式对应的总体单元数与校准行数之比约为 3.06–9.20。保留[等块对照](../results/research/prediction_v3_1/aci_weight_ablation.csv)，另按历史各路线及模式的单元占比更新实际发出区间的失覆盖率，步长和核参数保持不变。首次和复算的点预测、概率、留一路结果及等块对照端点均逐行核验。复算需要新年度或真实外部路网独立验证。
- 本地核验的 JTG 5210—2018 第 7.4.3 条、表 7.4.3 对高速及一级沥青的 PCI、RQI、RDI、PBI、SRI 权重为 0.35、0.30、0.15、0.10、0.10，SRI 与 PWI 可二选一。按此公式逐次抽样合成，需求所列 0.35、0.40、0.15、0.10（SRI 或 PBI）作为独立 `scenario_profiles`，可用 `PanelForecastAdapter(scenario=True)` 选用。输入等级、阈值和路面类型按行解析，未知权重时保留 PCI。

### 探索性结果与限制

- [预测时可知分层](../results/research/prediction_v3_1/known_stratum_coverage.csv)中，总体 PCI 覆盖为 9,111/11,052（82.4376%），进入 77.5%–82.5% 的验收带。相对 v3，平均宽度 3.622→3.409 分，Winkler 7.552→7.795 分。[2,000 次配对重采样](../results/research/prediction_v3_1/bootstrap.csv)按路线与起点 1 km 区块整体抽取，452 块。Winkler 差值的 95% 区间为 [0.128, 0.360]，总体区间得分变差。
- 起报时已知的 `pci_fallback & PCI_t < 90` 只有 38 行、21 块，局部有效块数中位数为 23.53，有限秩饱和 0 行。覆盖 13/38→30/38（34.21%→78.95%），配对差值 44.74 个百分点，95% 区间 [29.62, 58.97] 个百分点。[组件分解](../results/research/prediction_v3_1/low_fallback_ablation.csv)显示，仅用核加权区间覆盖 24/38，持续性区间覆盖 23/38，包住两区间的最小闭区间才达到 30/38，平均宽度从 v3 的 8.79 增至 18.10 分。按[事后次年结果](../results/research/prediction_v3_1/posthoc_outcome_diagnostics.csv)筛选的低分降级组为 10/274→33/274（12.04%），仍难覆盖大幅下跌。
- [概率评分](../results/research/prediction_v3_1/probability_scores.csv)中，v3 降级组 2,089 行预警概率为零，其中 153 行实际低于 90 分。全样本的零概率漏报为 243→0。Brier 0.046710→0.044602，对数损失 0.686456→0.159428，ECE 0.034861→0.021859。仅与 v3.1 未校准尾部相比，校准后的 Brier 略差（原为 0.044567），对数损失及 ECE 改善。全体平均预警概率 3.55%，实际低分占比 5.58%，降级组分别为 3.73% 和 11.34%。消除零概率漏报后仍有风险低估。PBI 的 23,139 个拟合样本中 99.79% 没有变化，下降 18 例、回升 31 例，各方向幅度恒定，按经验分位预测。[分支记录](../results/research/prediction_v3_1/branches.csv)分别呈现理论收缩权重及实际树权重。
- 五项联合框覆盖 7,793/8,634（90.26%），联合框中 PCI 平均宽度 16.897→6.913 分，下降 59.09%，全幅 [0,100] 区间 36→0。五项平均宽度 7.908→7.916 分，不能将 PCI 缩窄比例推广至全部分项。[PQI 分布](../results/research/prediction_v3_1/pqi_copula_comparison.csv)采用 3,432 条历史完整 PIT、Ledoit–Wolf 收缩和 2,000 个对偶样本。v3 同秩重建、同边际同秩、Gaussian、Student-t 的经验 CRPS 分别为 0.46935、0.46597、0.46192、0.46310。保留预设 Student-t 主结果，其原始 q10–q90 覆盖 69.87%，共形校准后 82.09%。
- [留一路](../results/research/prediction_v3_1/loro_comparison.csv)使用 2022、2023 两个内层起报年的 140,688 条供体折外预测，严格优于持续性的路线由 3/7 变为 5/7。宏平均 MAE 1.76176→1.61450，微平均 1.53943→1.46454，微平均差值 95% 区间 [−0.1184, −0.0323]，配对 p=0.0015。新博和新阳东仍由持续性胜出。
- [运营合同表](../data/prediction_v3_1/operational_2025_v3_1.parquet)含 14,090 行、209 列，旧版 178 列的顺序、类型、缺失位置一致。8,634 行五项齐备，5,456 行仅供 PCI。河惠莞 3,038 条降级行的支持数为 0，W1 为 0.614592，能量距离为 1.688961，[通用检测器](../results/research/prediction_v3_1/operational_ood.csv)给出 `HIGH_UNSEEN_ROUTE_MODE` 并使用 1.25 扩宽系数。另有 3,038 条同路线完整行正常。[合成迁移](../results/research/prediction_v3_1/generalizability_external_panel.json)覆盖 4 路 384 单元、单路线 96 单元。冻结模型无合成训练样本时仍输出 384 条 PCI、261 条可用 PQI，未见路线模式全部识别。仅验证接口与数值行为。
- [五年包络](../data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet)按 2026–2030 年、四种交通情景保存 281,800 行，每行并列未加权、稳定 IPCW、p95/p99 缩尾和双重稳健增广。历史起点 41,820 行，保留 37,968 条跃迁，逐行核对模式。与相同截止年和相同名册下的 v2 软约束链相比，未加权轨迹的最大绝对误差为 5.69×10⁻¹⁴ 以内。[中增长情景](../results/research/prediction_v3_1/markov_ipcw_sensitivity.csv)下，2030 年全网预警率为 6.32%–6.83%，受删失机制与正值性假设限制，不作因果、结算或置信区间解释。

### 外部面板用法

`PanelForecastAdapter.adapt` 同时接收 DataFrame 和 Parquet 路径。必备列为 `route_id`、`segment_id`、`as_of_year`、`pci_standard_t`，历史面板还需 `target_pci_standard_t1`，缺失 `after_eval_year` 时按相邻年度配对。含桩号时以 `start_stake_m` 划分公里块，否则可给出 `spatial_block_id`。两者皆无时将整条路线视为一个区块。若自动划分后无法构成独立的拟合与区间折，则使用较早年度前推校准并标记 `temporal_only_nex_cqr`。至少需要一次模型拟合和随后一个有结果的前推校准年度。外部数据需自行保证字段在起报时可得。

```python
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter
from pavement_knowledge.prediction_v3_1.forecast import fit_forecaster

adapter = PanelForecastAdapter()
history = adapter.adapt(panel, cutoff=t)
snapshot = adapter.adapt(panel, origin=t)
bundle, partitions, branches, rolling = fit_forecaster(history, cutoff=t)
predictions, distributions = bundle.predict(snapshot, compare=True)
delivery = snapshot[["route_id", "segment_id", "as_of_year", "tau_crit"]].join(predictions)
```

### 复现实验与回归

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=42 PYTHONPATH=.:src
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 MKL_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/road_kg_phaseb_work/mpl
environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/prediction_v3_1/run_pred_v3_1_experiments.py --verify-replay
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_pv31 -W error::FutureWarning -p no:cacheprovider --tb=short -ra tests/prediction_v3_1

# 旧检索测试使用独立临时副本。复制时目标目录尚不存在。
cp -R databases/p7_index /private/tmp/road_kg_phaseb_work/p7_index
export PK_RETRIEVAL_INDEX_DIR=/private/tmp/road_kg_phaseb_work/p7_index
export PK_EMBEDDING_PYTHON="$PWD/environments/agent/.venv/bin/python" PK_EMBEDDING_DEVICE=cpu
export PK_EMBEDDING_PATH="$HOME/MyModels/bge-m3" PK_RERANKER_MODEL="$HOME/MyModels/bge-reranker-v2-m3"
export PYTHONPATH="$PWD:$PWD/src:$PWD/environments/agent/.venv/lib/python3.12/site-packages:$PWD/.venv-embedding/lib/python3.12/site-packages"
export TOKENIZERS_PARALLELISM=false HF_HUB_OFFLINE=1
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_pv31 -W error::FutureWarning -p no:cacheprovider --tb=short -ra tests/prediction_v3_1 tests/prediction_v3 tests/prediction_v2 tests/prediction/test_markov_five_year.py tests/audits tests/test_baseline_preservation.py tests/knowledge_v4_1 tests/decision_v2
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_pv31 -W error::FutureWarning -p no:cacheprovider --tb=short -ra
```

- [验收记录](../results/research/prediction_v3_1/acceptance.json)的 13 项数值检查通过。两次全量重建和另一独立进程的 26 份产物逐字节一致。最终选型冻结摘要 `932844d81646327f13d88398f185add08f779e5868f47190e709dbfbde7ef3e3`，交付清单 SHA-256 为 `8fd5bbfa938ff91a6b592d8d07d7266792b73500f65830e28c6a93ad12f63cf6`。逐项复查 229 份输入、12 份代码与配置、专项测试和全部交付物。9 份核心清单 830 项、5 个锁定前端、9 份附加清单、开工前记录的 258 个文件和 C6、V2、V2.1、V2.2 的 561、34、40、46 项均无本次漂移。数据和研究结果按仓库既有规则在本地保存。
- Phase B 专项 44 项通过（4.36 秒），上列联合回归 243 项通过（28.47 秒）。另对三路线、多等级的 90 条合成起报行，分别将下一年标签替换为全 0 与全 100。两次历史训练诊断、ACI、相关矩阵、186 列预测和三种 Copula 输出逐值相同。目标路线历史标签扰动另由专项测试覆盖。
- 最终全仓 1,443 通过，4 失败（410.96 秒），0 个 FutureWarning。4 个 UserWarning 均为原始工作簿缺省样式。四个失败在开工前同样出现，未改动历史断言、数据或验收清单。Darwin arm64 下 PyTorch 已编译 MPS，但本环境无法分配 Metal 张量。P11 旧测试读取 `data/benchmark/research/alignment_benchmark.jsonl`，登记路径为 `data/benchmark/route_a/p11_alignment_benchmark.jsonl`。核对登记 SHA-256 后，在临时目录映射旧路径重跑原测试，2 项均通过。P0 记录 8 份标准，当前有 9 份，多出的为 JTG/T 5521—2019 核验节选。P4 旧清单与当前原始汇总 MD、JTG 5210—2018 核验文本的摘要不一致。现有 137 项清单与 P4 的固定条数也不支持无损覆盖新增标准。
- MPS 可用的宿主机及旧版审计资料归档、基准路径迁移需单独处理。本次未将预测结果接入线上服务，未启动下一阶段。

## 2026-12-14 Phase C · Decision v3

[阶段报告](../results/research/decision_v3/decision_v3_report.md) · [数值验收](../results/research/decision_v3/acceptance.json) · [交付清单](../results/research/decision_v3/manifest.json) · [六张工程台账](../results/research/decision_v3/ledgers/) · [参数](../configs/decision_v3/decision_v3.yaml) · [工法目录](../configs/decision_v3/treatment_lcca_catalog.yaml)

### 研究范围与证据

- 在 `decision_v3` 隔离目录逐项校验 Phase A 证据矩阵和组合 VoI 预览、Phase B 年度预测和五年 IPCW 包络的 SHA-256，核验登记 H1、H2、H3 与 v2 清单。只读打开工程事实 DuckDB，按单元、路线、方向、车道、桩号及来源匹配。未改变原始资料、封存版本、两个锁文件、线上服务或盲评材料，未发起外部调用。
- 14,090 个运营单元中严格开上界 388 个、闭上界 389 个。按 H1 隔离记录生成 36 个空间块，严格口径下 138 个候选进入[待复测队列](../results/research/decision_v3/pending_field_reinspection_queue.csv)，保留 250 个。只在相同路线、方向、车道上使用实有过渡单元。异常块、候选缺口和工法不可用均不能触发施工长度豁免。
- 结构边界按 `segment_structure_mapping` 与 `pavement_structures` 复核。H3 原标签为 56 个桥梁、6 个隧道、16 个路基。区间叠置显示这 16 个待核路基均有桥梁重叠，按相交范围共 72 个涉桥、6 个涉隧，46 个与构造物部分相交。混合单元只在专项核验中计一次费用。实际桥间净长计入混合单元内的路基余长，例如 K322+459 至 K322+993 为 534 米，不能按中间 400 米完整单元豁免 500 米下限。
- [表 D.4.4 复算](../results/research/decision_v3/appendix_d_replay.json)十行逐字核验。按有序、区间、均匀三种权重各抽样 10,000 次，种子 42，分别归档 388 × 388 的完整名次概率矩阵。主组前 50 稳定 8 个、争议 94 个、暂缓 286 个，平均秩熵 4.1732 nat。三组共 14,614 对[争议单元偏好概率](../results/research/decision_v3/smaa_contested_pairs.csv)。第一名和前 50 的条件中心权重分列，未命中时保留空值。
- [工法与单元明细](../results/research/decision_v3/unit_treatment_lcca.parquet)记录 1,428 个已计价组合，含扩展证据区与过渡段。主口径纯候选 770 项，允许连接 949 项。只读复用 `agent.economics.evaluate` 与 `compare_life`，折现率 4%、分析期 8 年，另测 3% 与 5%。第 1 年使用年度中位数，后续借助中增长 IPCW 相对变化和年损失假设。工法恢复系数、更新周期、进场费、最低施工长度、附属费和再生抵扣按参考情景处理。普通微表处使用超级微表代理价，另测仅用直接价格的情景。按上限价与寿命下端展示，工程量以检测面积试算。
- 旧风险暴露目标在每个单元内不随工法变化。风险缓解、性能面积和证据紧迫度三个新目标分别在 207 个单元内随工法变化。高韧超薄磨耗层在相同约束下旧目标重放 0/24 档入选，新目标 19/24 档入选。系数为研究偏好，份额不能解释为工法因果效果。

### 投资对照与工程台账

- [两种连片方式各 12 档](../results/research/decision_v3/pareto_budget_frontier.csv)涵盖 50 万至 1,000 万元。每段同工法按米累计施工长度，起点一次计费，桥隧两侧有实体阻隔且全走廊短于工法下限时才豁免。原 v2 稳健法在 500 万元档有 78 个孤立百米，剔除 4 个物理豁免后为 74 个。v2 原连片法分别为 74 和 70 个。本期 24 档全部没有非豁免孤立百米或其他非豁免短段。展示档仍有 11 个物理豁免孤立百米。
- [96 行同预算对照](../results/research/decision_v3/matched_baseline_duel.csv)共用候选、施工长度、实际可变费、进场费和安全承诺。两种贪心与 MILP 使用同一综合目标并按合并施工段后的实际边际费用计算。相对同档较优贪心，MILP 18 胜 6 平。[等支出上限复算](../results/research/decision_v3/matched_spend_audit.csv)进一步把上限收紧至较优贪心的实际账单，2 胜 22 平。允许连接的 150 万元和 200 万元档分别少支出 4,375 元和 9,375 元，综合目标提高 0.147% 和 1.352%。500 万元档两种比较均持平。不同预算可能对应同一饱和解，不能当作独立实验重复。
- [ε 约束](../results/research/decision_v3/epsilon_pareto_grid.csv)在风险和紧迫度下限下最大化性能面积。216 格中 195 格可行，按模式、预算和三目标去重后有 66 个网格内非支配向量。已记录最大 MIP 相对间隙为 9.92×10⁻⁶。[安全策略](../results/research/decision_v3/safety_policy_sensitivity.csv)共 120 组，[其他敏感性](../results/research/decision_v3/scenario_sensitivity.csv)共 54 组，覆盖路线限额、信念门槛、证据区域、价格与寿命、折现、绿色抵扣、进场费、最低施工长度和空间掩码。
- 展示档选用 500 万元、允许同车道最多 200 米过渡段，纯候选对照入选 81 个。允许连接时 129 个需求单元与 21 个过渡单元组成 36 个施工段，共 15 车道公里。可变费 4,286,250 元、进场费 713,500 元，余 250 元。PVC 9,043,134.66 元，EUAC 1,343,157.34 元/年，情景性能面积增益 10,875.11 ㎡·年。过渡单元计费且不计入需求收益。
- 安全优先按 35% 上限预先承诺 1,647,625 元，已计入路面支出。95 个复核信号中覆盖 47 个，含 PCI 至少 90 的 39 个。其余 31 个转专项、17 个无连续施工窗口。允许连接的 200 万元档，优先策略覆盖 41 个，一般竞争覆盖 35 个。500 万元档均为 47 个。78 个专项单元按整段核验长度另列 435,000 元。独立 VoI 预算列支 499,840 元，保留 937 条原始检测包及 21 个过渡单元待编检测包。已有包仍未覆盖 37 个入选需求单元的全部 L2 缺项。
- 设计段、安全、专项、补测与质量清单分别为 36、95、78、958、796 行。[预算工作簿](../results/research/decision_v3/ledgers/06_budget_route_summary.xlsx)含总览、路线、工法、预算对照四页，已核实汇总、公式缓存和渲染。每段均有共同 L1 备选，其中 14 段备选可计价，22 段备选待询价。质量清单保留原始行号、表头、实测项目、方法频率及表注。桥隧直接依据为 JTG 5142—2019 §12.1.4–5，§9.1.5 和 §9.2.1 核对罩面条件。超薄工法类比 JTG 5220—2020 表 5.2.2，须按材料和设计复核。
- [合成迁移验证](../results/research/decision_v3/generalizability_external_network.json)使用 5 条新路线、5 类公路等级、120 个 100 至 300 米变长单元和两种自定义工法。13 项检查通过，90 万元预算、40% 路线限额下入选 39 个单元，支出 897,727.50 元。该验证只覆盖接口和数值行为，真实外部路网验证、工程师复核、实际施工条件和结算价格均待补充。

### 复现命令

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=42 PYTHONPATH=.:src
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 MKL_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/road_kg_dv3_work/mpl
mkdir -p "$MPLCONFIGDIR"
environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/decision_v3/run_decision_v3_pipeline.py --verify-replay

# 本次测试使用独立索引副本，首次复制时目标目录尚不存在。
test -d /private/tmp/road_kg_dv3_work/p7_index || cp -R databases/p7_index /private/tmp/road_kg_dv3_work/p7_index
export PK_RETRIEVAL_INDEX_DIR=/private/tmp/road_kg_dv3_work/p7_index
export PK_EMBEDDING_PYTHON="$PWD/environments/agent/.venv/bin/python" PK_EMBEDDING_DEVICE=cpu
export PK_EMBEDDING_PATH="$HOME/MyModels/bge-m3" PK_RERANKER_MODEL="$HOME/MyModels/bge-reranker-v2-m3"
export PYTHONPATH="$PWD:$PWD/src:$PWD/environments/agent/.venv/lib/python3.12/site-packages:$PWD/.venv-embedding/lib/python3.12/site-packages"
export TOKENIZERS_PARALLELISM=false HF_HUB_OFFLINE=1
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_dv3 -W error::FutureWarning -p no:cacheprovider --tb=short -ra tests/decision_v3
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_dv3 -W error::FutureWarning -p no:cacheprovider --tb=short -ra
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_dv3 -W error::FutureWarning -p no:cacheprovider --tb=short -ra tests/decision_v3 tests/decision_v2 tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3 tests/prediction_v2 tests/prediction/test_markov_five_year.py tests/audits tests/test_baseline_preservation.py tests/agent_h3
```

### 验收结果及未通过项

- 两个独立 Python 进程各完整重建两次，29 份产物及清单逐字节一致。交付清单 SHA-256 为 `2d52d5ab0873cef4c59f8652b353a7961b73d905d22bccada375967fc660f573`。复查 408 项输入摘要与 14 份实现、配置和测试文件。9 份 F0 清单的 830 项、5 个锁定前端、9 份附加清单、Phase A/B、C6 及 V2/V2.1/V2.2 的 561/34/40/46 项均无漂移。开工前单独记录的 300 个保护文件逐一复核，`drift=[]`。
- 本期专项 **54 项通过**（5.54 秒），含 15 组独立穷举、96 套对照方案的费用与目标重算、完整排名矩阵、质量原文行、补测包与工作簿缓存。联合回归 **386 项通过**（84.22 秒），覆盖 H3、Phase A/B/C、预测、v2 决策和基线守卫。另以种子 271828 临时生成 180 个小路网，逐一穷举与 MILP 最优目标一致。独立从构造物表反查 24 档 225 次豁免入选的最近实体边界，涉及 15 个单元，全部匹配，下限与净长的最小差值为 6 米。
- 全仓 **1,497 项通过，4 项失败**（329.09 秒），0 个 FutureWarning。4 个 UserWarning 均为既有 Excel 文件缺少默认样式。4 个失败项开工前已单独复现，本期未改动旧测试、保护基线或已登记服务。全仓零失败目标仍未达到。
  - Pred-S2 的 MPS 硬件测试要求 Darwin arm64 可分配 Metal 张量。当前 Agent 环境中 PyTorch 2.15.0 已编译 MPS，但设备不可用。用相同合成输入在 CPU 上运行两次，输出与两组梯度最大差值均为 0，MPS 验证仍待具备设备访问能力的环境。
  - P11 旧测试使用 `data/benchmark/research/alignment_benchmark.jsonl`，登记文件为 `data/benchmark/route_a/p11_alignment_benchmark.jsonl`。核对 300 题、开发与测试组零交集及登记摘要后，仅在临时目录映射旧文件名，原测试文件 2 项均通过。
  - P0 早期清单登记 8 份规范，目前有 9 份，新增 JTG/T 5521—2019 核验节选。P4 旧版 137 项中 135 项字节相同，汇总 Markdown 仅还原 CRLF 即可复现原摘要，旧 JTG 5210 文件摘要对应已隔离的误标 JTG 5211—2024。当前 138 份原始资料与规范逐项匹配 Phase B 清单。另行核对 P0 的 10 项对账指标、5 个原表定位值、字段识别和读取状态均通过。
- 待办为版本化旧审计资料与测试路径迁移、MPS 实机复验、真实路网外验及工程参数核定。未启动后续阶段，未审批、签发或派工。研究输出遵照已有忽略规则保存在本地。

## 2026-12-14 · Phase D 只读养护研究台

### 交付和口径

- [启动器](../scripts/research_v3_workbench.py)默认只监听本机 `127.0.0.1:8780`。根路径跳转到 [工作台](http://127.0.0.1:8780/research_v2/)。[独立后端](../src/pavement_knowledge/research_v3_ui/)只读加载 Phase A/B/C 发布目录。除单单元补测推演使用 POST，其余接口均为 GET。没有对话、外部模型或审批派工入口。8000、8771、既有前端、数据库、锁文件和上游版本均未变动。
- [离线页面](../app/research_v2/)用原生 ES 模块、Canvas 和 SVG 实现。车道图按实际桩号定位构造物、安全复核、分布外告警、v2 孤立百米和 v3 连片方案。明细表支持键盘选段。所选单元联动预测、工法和原始来源。排序页可反向定位到车道图。五张图导出独立矢量文件。证据抽屉按审核原文和 Phase C 锚点显示规则、原表定位与工程台账。
- [配置](../configs/research_v3_ui/workbench.yaml)支持 `--config` 或 `--data-root`。外部目录须提供 A/B/C 同构发布表、清单和知识配置。可复用已核验规范或通过 `standards_root` 指定独立快照。默认从归档主方案取 500 万元，缺该档时按排序取中间节点，偶数个取居中的较大节点。显式非节点请求取最近可行节点，同距取较小值。所有路线、车道、工法、检测包、权重与预算节点由 `network_meta` 提供。
- 运营数据为 7 条路线、14,090 个单元、388 个严格候选。12 档预算和两种连片方式组成 24 个独立主解，另有 4 个路线限额解。默认支出 4,999,750 元，129 个需求单元和 21 个过渡单元组成 36 个施工段。限额解仅提供归档档位，R 编号按同车道、连续桩号和同工法重建。无匹配方案时留空，未把旧预算的 ε 网格或对照沿用到新组合。台账固定于 Phase C 展示方案，下载字节与归档一致。
- 20 个等概率中点在归档分位数之间线性插值，超出已发布范围后取端点。临界概率直接读模型输出。PCI 降级模式保留 PQI 缺测。补测只代入未观测字段，假设取值、条件结果与期望增益分开列示。缺少外部交通量或服役年限等重排输入时，异常块隔离明确标为原全网名次过滤。

### 执行与复现

在仓库根使用隔离解释器。旧检索测试使用临时索引副本。下面的日志和合成目录在临时目录内，本地报告保留必要的摘要和开工前指纹。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 MKL_NUM_THREADS=1
d=/private/tmp/road_kg_ui_checks
export MPLCONFIGDIR="$d/mpl" PK_RETRIEVAL_INDEX_DIR="$d/p7_index"
mkdir -p "$MPLCONFIGDIR"
test -d "$PK_RETRIEVAL_INDEX_DIR" || cp -R databases/p7_index "$PK_RETRIEVAL_INDEX_DIR"
export PK_EMBEDDING_PYTHON="$PWD/environments/agent/.venv/bin/python" PK_EMBEDDING_DEVICE=cpu
export PK_EMBEDDING_PATH="$HOME/MyModels/bge-m3" PK_RERANKER_MODEL="$HOME/MyModels/bge-reranker-v2-m3"
export PYTHONPATH="$PWD:$PWD/src:$PWD/environments/agent/.venv/lib/python3.12/site-packages:$PWD/.venv-embedding/lib/python3.12/site-packages"
export TOKENIZERS_PARALLELISM=false HF_HUB_OFFLINE=1
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_ui_v3 -W error::FutureWarning -p no:cacheprovider --tb=short -ra tests/research_v3_ui > "$d/ui.log" 2>&1
test -d "$d/external" || cp -R /private/tmp/road_kg_ui_v3/unseen0 "$d/external"
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_ui_v3 -W error::FutureWarning -p no:cacheprovider --tb=short -ra > "$d/full.log" 2>&1
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_ui_v3 -W error::FutureWarning -p no:cacheprovider --tb=short -ra tests/research_v3_ui tests/decision_v3 tests/decision_v2 tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3 tests/prediction_v2 tests/prediction/test_markov_five_year.py tests/audits tests/test_baseline_preservation.py tests/agent_h3 > "$d/joint.log" 2>&1
```

运行工作台只需以下第一条命令。第二条在单独端口验证合成路网。Node 仅用于审计，本次为 v24.24.0。临时审计目录装有 jsdom 27.4.0、@napi-rs/canvas 0.1.80、axe-core 4.11.0，未写入项目依赖。审计优先尝试 Playwright。无原生浏览器时改用 DOM 和原生 Canvas。下列服务分别在独立终端启动。

```sh
environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/research_v3_workbench.py --host 127.0.0.1 --port 8780 --config configs/research_v3_ui/workbench.yaml
environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/research_v3_workbench.py --host 127.0.0.1 --port 18780 --config configs/research_v3_ui/workbench.yaml --data-root /private/tmp/road_kg_ui_checks/external
d=/private/tmp/road_kg_ui_checks
runtime="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node"
export PATH="$runtime/bin:$PATH" NODE_PATH="$d/deps/node_modules:$runtime/node_modules" PLAYWRIGHT_BROWSERS_PATH="$d/browser"
environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/audit_research_v3_ui.py --before "$d/before.json" --external "$d/external" --prior "$d/prior.log" --ui "$d/ui.log" --joint "$d/joint.log" --full "$d/full.log"
```

如无开工时的临时文件，可省去 `--before`，从已交付清单读取原指纹。缺少的测试日志参数可省略，审计器不会补造测试结果。[审计报告](../results/research/ui_audit_v3/ui_audit_v3_report.md) · [配色明细](../results/research/ui_audit_v3/wcag_contrast_audit.json) · [清单](../results/research/ui_audit_v3/manifest.json)

### 数值、交互与隔离复核

- 回放 169,080 条工法筛查，判定、L2 核验、硬支持区间、建议符合度和折扣后支持度均一致。核验 14,090 组 PCI、8,634 组 PQI 分位点和区间。独立从 Phase C 适配器重算隔离后的 250 个候选，三组 SMAA-2 名次矩阵最大绝对差均为 0。12 档旧基线孤立统计与 28 个方案的费用、施工长度、工法占比均通过复核。
- 三条陌生合成路线覆盖高速公路与一级公路、变长单元、自定义工法、检测包和预算。测试阻断本地工程表、决策表和数据库读取，独立加载外部发布目录。并发补测场景只使用内存，测试对比请求前后内容及修改时间，并在请求期间拦截 Python 文件打开操作。
- 另用同一解释器按候选状态、构造物、预测模式、OOD 等级、安全复核和异常块复测状态分层，每种现有组合取首个单元。24 个单元分别枚举 16 种检测包子集和通过、未通过两种假设，共 768 次。逐次复算检测成本与硬不确定度变化，核实已有观测未被覆盖、同一包组合的事前期望增益不随假设结果改变，65 个归档文件的摘要与修改时间均一致。该检查验证计算行为，不估计现场通过率。
- 普通文字、控件和图形共 55 组对比度通过。按 sRGB 相对亮度计算，`#4d5c57` 对白底为 7.037∶1，对画布为 6.525∶1。旧色 `#6b7c77` 对白底为 4.398∶1。8 项离线与键盘静态检查、8 个 ES 模块语法检查、原路网 33 项与合成网 28 项 DOM 交互检查均通过。axe-core 通过 27 条，无违规、无未决项。未获原生浏览器窗口访问，真实窄屏布局、原生模态焦点和读屏器仍待实机核验。本次未做完整 WCAG 认证。
- 9 份 F0 清单共 830 项、5 个锁定前端、9 份附加清单、Phase A/B/C 分别 229、268、451 项和开工前 120 份独立文件指纹均无漂移。未修改原始工程资料、规范、旧验收断言或历史发布清单。
- 使用相同的测试日志独立运行两次完整审计，三份交付文件逐字节一致。核验 22 份代码、配置、页面和测试文件及两个输出摘要。Phase D 清单 SHA-256 为 `ff7dd9baf4649fcf0d850bb917930d729b7f5881e7c3bc064ac958eae4a4059e`。
- 全网 14,090 个单元均能定位到原始观测与筛查条款。2,875 个单元触发规范排除、预处治或建议偏离，按单元、工法、规则去重共 6,060 条。工法目录的适用范围排除另列。有筛查依据且未触发异常事件的单元仍可查看条款、输入值和待核字段。将合成发布目录改为自定义路径后，三个路段的 12 个单元均可查询，35 个外部文件摘要一致。

### 测试与已知边界

- Phase D 专项 **28 项通过**（6.49 秒），阶段联合回归 **414 项通过**（96.02 秒）。均无 FutureWarning。开工前以相同参数运行 `tests/test_data_audit.py`、`tests/test_knowledge_extraction.py::test_p4_raw_and_standard_files_sha256_untouched`、`tests/test_alignment_experiment.py` 与 `tests/prediction/test_pred_s2_neural.py::test_mps_neural_forward_backward_is_repeatable`，6 项通过、4 项失败。
- 全仓最终结果为 **1,525 项通过、4 项失败**（329.99 秒），0 个 FutureWarning，4 个 UserWarning 均来自旧 Excel 的默认样式缺失。失败测试的完整名称与开工前复现结果相同。全仓零失败目标尚未达到。
- P0 早期清单登记 8 份规范，现有 9 份，新增 JTG/T 5521—2019 核验节选。P4 的 137 项旧摘要中 135 项相同，汇总 Markdown 在内存中恢复 CRLF 后命中旧摘要，另一项对应已隔离的误标 JTG 5211—2024。另查当前 138 份原始资料与规范，逐项匹配 Phase B 清单。P0 的 10 项对账指标及 5 个原表定位值均正确。
- P11 测试读取 `data/benchmark/research/alignment_benchmark.jsonl`。登记清单使用 `data/benchmark/route_a/p11_alignment_benchmark.jsonl`。300 题及 SHA-256 与登记清单一致。仅在临时目录映射旧文件名后运行未修改的 `tests/test_alignment_experiment.py`，2 项通过。仓库路径保持原状。
- Pred-S2 在 Darwin arm64 上要求 MPS 硬件可用。当前 PyTorch 2.15.0 报告已编译 MPS、设备不可用。以该测试的合成输入在 CPU 上重复计算，输出、GRU 梯度及嵌入梯度的最大差值均为 0。硬件断言留待可用的 Metal 设备环境复验。
- 后续依赖为旧审计资料的版本化、P11 旧路径迁移、MPS 和原生浏览器实机验证及独立真实外部路网。未启动新研究阶段，未签发、报送或派工。审计产物遵循已有 `/results/` 忽略规则，保存在本地工作区。

## 2026-12-14 Phase E · Thesis evaluation v3

### 交付范围和复核口径

[阶段报告](../results/research/thesis_evaluation_v3/thesis_evaluation_v3_report.md)将第 3–5 章九项实验对应到[消融总表](../results/research/thesis_evaluation_v3/ablation_master_summary.csv)、[统计记录](../results/research/thesis_evaluation_v3/statistical_tests.json)与[图件](../results/research/thesis_evaluation_v3/figures/)。[独立包](../src/pavement_knowledge/thesis_evaluation_v3/)只读使用 A–D 发布和历史基线。配置位于 `configs/thesis_evaluation_v3/blind_protocol.yaml`，含协调人专用随机种子，禁止随评审副本发送。没有调用外部 API、语言模型或对话测评，没有修改登记服务入口。

- 两份统计文件逐项对应 1,699 行，每行标明来源与方法。273 项配对检验包括 12 项整题置换、260 项公里块自助检验、1 项整路穷举。另有 20 项删失敏感带宽只给条件区间。方向统一为模型减对照，题内证据组和同一路线公里块的车道不拆开。整题置换 10,000 次，配对公里块重抽 2,000 次，随机种子 42。p 值未做多重校正，2024→2025 已解封，均按探索性分析解释。
- **Exp-K1–K3** 按来源、单元与工法对齐旧版 1,059 个 NEG，其中 670 个恢复为建议范围偏离，1 个转预处治。缺 PSSI 的就地热再生 L2 通过标志从 313/313 降到 0/313，实际双 L2 仍为 0。50 万元补测下期望新增双 L2 为 274.5，属于情景期望。历史 96 题的 D−E 依次为 −7、−10、+4。未暴露文件有 21 题，其中 2 题无计分目标，19 题合计 61 个必需组，D−E 为 +14、+14、+23。v4.1 对 v4 的增量 p 分别为 0.000800、0.064694。非挤出由约束保证，未测量最终答案正确率。
- **Exp-P1–P3** 全体 11,052 行、452 个空间块。Brier 从 0.046710 降至 0.044602，零概率漏报 243→0，回退组平均风险 3.73% 仍低于实测 11.34%。起报已知低分回退组覆盖 13/38→30/38，均宽 8.79→18.10 分，事后次年低分回退组仅覆盖 33/274。总体 PCI 覆盖 82.4376%，略高于原计划 82% 上界。联合框 PCI 宽度压缩 59.09%，全宽 36→0，五项均宽未见缩小。归档未含独立边际，用截至 2024 年历史重放三种原始抽样，逐一核对 SHA-256 后，固定边际与随机数，以单位相关矩阵补算对照。Gaussian 对独立边际的 CRPS 差为 −0.000033（p=0.484258），Student-t 为 +0.001143（p=0.000500）。
- **Exp-P4** 留一路相对持续性的胜出路线为 3/7→5/7，微平均 MAE 1.53943→1.46454（p=0.001499）。供体折外门控及 OOD 收缩混合持续性、K1 与有效的 K2abc 特征。K2d 在历史训练中无变异或全缺，不能将改善归给案例先验。按路线等权枚举 128 种符号组合，p=0.21875。去除广云测试行后微平均差为 −0.01242，95% 区间 [−0.04771, +0.02090]。归档仅有留一路点预测，未补造 CRPS。五年中增长情景 2030 年预警率敏感带宽为 0.518 个百分点，区间只反映固定转移链下运营名册重抽。
- **Exp-D1–D2** 对冻结离散方案逐个核对原 H3 选项，旧目标另在现行费用与施工约束下重放。较优贪心对照的同预算、收紧支出上限、实际账单等式三种口径分别为 18 胜 6 平、2 胜 22 平、0 胜 24 平。对三类对照共重建[72 份严格等支出解](../results/research/thesis_evaluation_v3/strict_equal_spend_certificates.csv)，含每次进场费。500 万元允许过渡时非豁免孤立百米 74→0，按 JTG/T 5310—2026 第 6.3.1 条设置的安全优先情景覆盖 47/47 个可行窗口与 47/95 个全部复核信号，净效益代价 1.0350%。路线预算上限从不限到 40% 时支出 Gini 为 0.6575→0.5482。广云 654 条原隔离记录涉及 36 个公里块，35 块另含 138 个候选，剔除同块后保留 250 个。三组 SMAA-2 对齐后 Kendall τ-b 为 0.9238–0.9770。

### 四层联测、论文图和独立评阅

- [跨路网审计](../results/research/thesis_evaluation_v3/generalizability_master_audit.json)以临时生成的 4 条目标路线、3 种等级、上下行与混合车道、100–300 米的 144 个单元为输入。6 条另建供体路线的 2,540 条留存跃迁用于拟合和前推校准，目标路线不入训。A 筛查 288 个单元工法对并求解补测，B 输出 144 个 PCI 区间、132 个 PQI 和 144 个未见模式告警，C 对 123 个候选执行 SMAA-2、两模式三档优化，桥隧 24 个专项无普通施工穿越。D 由 YAML 指向临时发布，进程内 TestClient 核验 12 条车道、144 个单元、288 个工法证据对、24 次正反补测、6 份台账下载及校验前后 35 份文件。无原路网 ID 混入。测试另将目标缩为 3 条路线、72 个单元，改变年份、桩长、预算和名称，阻断原业务数据读取。临时网络自动清理。未评价真实外部路网的精度。
- [出图核验](../results/research/thesis_evaluation_v3/figure_audit.json)使用已安装的 PingFang SC，最小文字对比度 5.1854∶1。六张图各含纯矢量 SVG 和 300 DPI PNG，固定 SVG 哈希盐、去除日期。按绘制边界逐一检查标签、警告和元数据，并查看导出的图面。
- [评审规程](../results/research/thesis_evaluation_v3/blind_pack/expert_blind_review_protocol.md)与[轨 A](../results/research/thesis_evaluation_v3/blind_pack/track_a_normative_voi_blind.xlsx)、[轨 B](../results/research/thesis_evaluation_v3/blind_pack/track_b_sectional_plan_blind.xlsx)有配套 CSV 和明细。轨 A 从缺 PSSI 的真实百米需求单元中分路线抽取 60 个不同底稿。原候选均有五项指标，缺少完整项目核验和施工设计材料，因此 L1/L2/L3 为评审任务，PCI 回退为主动遮蔽，结构与补充条件是明示假设。12 格各 5 对，120 条评分行、360 条工法依据。轨 B 为 7 路 × 500 万、1,000 万元两档，28 条评分行、524 条排程明细。交通量保留收费区间、方向和年份。保留两版本的费用边界，须记录排程差异造成的破盲风险。
- 协调人以固定 256 位种子和分域 HMAC-SHA256 独立置换每一对。母版 XLSX 与 CSV **各 916 个评阅输入格全空**，密钥单独生成，只作不解析内容的文件摘要校验。OOXML 成员顺序、关系 ID、创建时间和 ZIP 时间均已归一。[回收分析脚本](../scripts/thesis_evaluation_v3/analyze_blind_ratings.py)仅在 `/private/tmp` 下用虚构工作簿与虚构映射测试，核对线性与二次加权 κ、有序 α、含并列秩的精确双侧 Wilcoxon p 值和秩二列相关。尚无真实专家结果。仅向两位独立高工分发规程与空白工作簿副本，原件和种子由协调人保管。

### 执行命令和验收

在仓库根使用独立环境。先双重构建，随后依次运行专项与五阶段联合回归，最后复查清单和空白输入格。两条测试命令共用临时目录，按顺序执行。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export XDG_CACHE_HOME=/private/tmp/road_e_work/cache MPLCONFIGDIR=/private/tmp/road_e_work/mpl_check
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 environments/agent/.venv/bin/python -W error::FutureWarning scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-replay
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_phase_e -W error::FutureWarning -p no:cacheprovider -q tests/thesis_evaluation_v3
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_phase_e -W error::FutureWarning -p no:cacheprovider -q tests/knowledge_v4_1 tests/prediction_v3_1 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 environments/agent/.venv/bin/python -W error::FutureWarning scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

- [构建脚本](../scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py)分别启动两个独立 Python 进程。每次在 `/private/tmp` 生成新发布，成功后核对全部文件和清单的 SHA-256。目标已存在时只接受完全一致的版本。评分回收脚本不在发布流程内。
- Python 3.12.16、pandas 3.1.2、Matplotlib 3.11.2，工作簿使用本机托管的 Node v24.24.0、`@oai/artifact-tool` 2.8.244 与表格技能的本地校验工具 26.1213.11034。未安装依赖或改动任一锁文件。首次 Fontconfig 无权写入默认缓存，改用临时缓存后复核 12 个图文件逐字节一致。工作簿工具使用本地 ArrayBuffer 加载 WASM，提示仅影响加载方式。
- CSV 与 JSON 逐列逐值一致，统计行共引用 53 份不同的来源文件，均在清单内。报告的 24 个相对链接均已核实。六图共检查 310 个标签，重叠 0、缺字警告 0。两种格式中轨 A 各 720 个、轨 B 各 196 个专家输入格均为空白。
- 另在临时目录独立复核统计和费用。对每题差值做符号和频数递推，12 项置换的精确分布与抽样结果相符。v4.1 相对 v4 在回归集和未暴露集的精确双侧 p 分别为 0.0004883、0.0625。总表仍按约定报告 10,000 次置换结果。对全体 452 个公里块按抽中次数展开原始观测，重算 Brier、Log-Loss、ECE 和零概率漏报的差值、95% 区间及 p 值，与按块汇总算法最大绝对差小于 6×10⁻¹⁵。另沿同一路线、方向、车道与工法的物理后继关系遍历 72 对方案，独立重建 144 份账单，支出差均为 0 元，净效益复算最大绝对误差小于 1.3×10⁻¹¹ 等效平方米。
- 首次专项与联合回归均通过，车道筛选引发 pandas 元组比较弃用警告。改为将路线、方向、车道按列名显式对齐，在隔离副本双重构建，26 份输出与修正前完全一致，盲评母版和映射文件原样保留。最终[专项测试](../tests/thesis_evaluation_v3/test_thesis_evaluation_v3.py) **26 项通过**（16 秒），联合回归 **226 项通过**（42 秒），Phase A–E 分别为 74、44、54、28、26 项，均无警告。按范围未重跑全仓，Phase D 登记的 4 个历史失败未改动。
- [复现清单](../results/research/thesis_evaluation_v3/manifest.json)核对 323 个输入、16 个代码与配置测试文件、26 个输出，共 365 项。独立双重构建的 26 份输出及清单 SHA-256 逐一相同。Phase E 清单 SHA-256 为 `675fdc1b204cae96cd27f2178d5187eedc33cfb4935530b4702fefc174258d9a`。9 份 F0 核心清单共 830 项，未暴露基准清单 74 项，A–D 分别为 229、268、451、24 项，全部 `drift=[]`。开工时另存的 258 个文件指纹在回归后逐一比对一致，包含原始资料、规范、权威库、两套锁文件、受保护清单和上下游归档。
- 交付物按现有 `/results/` 忽略规则保存在本地。无需在线服务。后续依赖为两位高工独立评审、新年度实测与真实外部路网。未发放材料、未解盲、未替换服务，未进入其他研究阶段。

## 2026-12-14 Agent V4 Wave 2

完成 F5–F6。[LangGraph 编排器](../src/pavement_knowledge/agent_v4/orchestrator.py)按会话串行处理提问，每轮最多四批工具，独立调用并发执行，按计划顺序给回执编号。[会话层](../src/pavement_knowledge/agent_v4/session_state.py)使用 `SqliteSaver`，按项目版本、路线、单元与约束保存上游计算。修改路面预算只重算连片优化。更换允许工法、排除工法或权重时保留事实与预测，重算 SMAA、LCCA 和连片优化。重新加载会话后实际复用已保存的计算结果。

[DeepSeek 客户端](../src/pavement_knowledge/agent_v4/llm_client.py)默认离线。显式选择 `--live` 后读取本地模型配置，发送前检查问题和回执摘要，用 `BEGIN IMMEDIATE` 预占 V4 独立 500 次额度，失败也计次。[核验器](../src/pavement_knowledge/agent_v4/verifier.py)复核引用路径、执行模式、PCI 降级、分布外告警、方案版本与施工段费用。缺项目级检测时保留 L1 备选、信念与似然区间及 VoI 补测建议。核验失败保留上轮状态，不发布本轮报告。

### 运行与验收

在仓库根启动 [CLI](../scripts/agent_v4/cli_chat.py)。省略 `--prompt` 进入交互模式。使用已打印的会话 ID 可续接或直接导出。导入时先展示字段映射，`--yes` 只接受无歧义且无冲突的默认映射。

```sh
environments/agent/.venv/bin/python -B scripts/agent_v4/cli_chat.py --offline --project road_kg_default
environments/agent/.venv/bin/python -B scripts/agent_v4/cli_chat.py --offline --project empty --prompt '解释微表处的作用机理'
environments/agent/.venv/bin/python -B scripts/agent_v4/cli_chat.py --session "$SESSION_ID" --export-report "$OUTPUT_DIR"
```

实际验收使用以下命令，另用独立临时目录运行 `--collect-only` 核对数量。刷新[工具能力矩阵](../results/research/agent_v4/tool_capability_matrix.csv)后核对 11 个注册工具、参数和执行模式。

```sh
test ! -e databases/agent_v4/llm_usage_v4.sqlite3
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_agent_v4 -W error::FutureWarning -p no:cacheprovider -q tests/agent_v4/test_wave1_tools.py tests/agent_v4/test_wave2_orchestrator.py
test ! -e databases/agent_v4/llm_usage_v4.sqlite3
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B -c 'from pavement_knowledge.agent_v4.registry import export_capability_matrix; print(export_capability_matrix())'
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 environments/agent/.venv/bin/python -W error::FutureWarning scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

- [Wave 1](../tests/agent_v4/test_wave1_tools.py) 44 项和 [Wave 2](../tests/agent_v4/test_wave2_orchestrator.py) 29 项全部通过，共 **73/73**，无 FutureWarning。Wave 2 测试仅允许在各自的临时目录打开 SQLite，HTTP 使用进程内模拟，正式 V4 调用账本在测试前后均不存在。未访问旧客户端账本，未安装依赖或改动锁文件。
- 既有核验程序检查 F0 九份核心清单 830 项，未暴露基准 74 项，Phase A–E 分别为 229、268、451、24、365 项，均无漂移。线上服务入口未改动。

### 广云七轮离线演练

用临时 `db_dir` 和临时账本路径运行 `AgentV4`。七轮按顺序完成广云养护需求、未来三年快速衰减、500 万元试排、降至 350 万元并禁用就地热再生、对比取消原因、向抗滑风险倾斜、导出年度报告。七轮回执核验均通过，无模型调用。2025 年起报，筛查 758 个运营单元、138 个预防养护候选，三年情景目标为 2028 年。

| 演练版本 | 路面预算（元） | 建议支出（元） | 入选候选 | 施工段 | 覆盖安全复核单元 |
|---|---:|---:|---:|---:|---:|
| plan_v1 | 5,000,000 | 2,928,625 | 67 | 13 | 13 |
| plan_v2 | 3,500,000 | 431,500 | 12 | 3 | 5 |
| plan_v3 | 3,500,000 | 431,500 | 12 | 3 | 5 |

按施工段内实际单元对比，第二版移出 63 个单元，原工法均受限。此口径包含过渡单元。第三版未指定倾斜幅度，按研究情景将抗滑权重增加 0.2，安全预留上限从 35% 调至 50%。重新求解后入选单元、工法与支出均未变化，不能据此声称收益提高。

[HTML 年度建议](../results/research/agent_v4/wave2_guangyun/road_kg_default/plan_v3/annual_report.html) · [Markdown 年度建议](../results/research/agent_v4/wave2_guangyun/road_kg_default/plan_v3/annual_report.md) · [六张台账](../results/research/agent_v4/wave2_guangyun/road_kg_default/plan_v3/ledgers/)。[导出器](../src/pavement_knowledge/agent_v4/delivery.py)绑定活动项目和方案快照。示例文件按仓库原有规则留在本地，版本号独立于正式工作区。逐一核对六张台账与来源文件一致，解析检查 HTML 三张表、两种报告的相对链接、费用与离线依赖。Safari 未授权预览，未完成浏览器视觉验收。外部项目仅用合成区域数据验证，真实 DeepSeek 联调与独立外部路网验证仍待开展。

## 2026-12-14 Agent V4 Wave 4

### F8 离线基准与复现

[入口](../scripts/agent_v4/run_agent_v4_evaluation.py) · [单轮题](../configs/agent_v4/eval_tasks_v4.jsonl) · [多轮场景](../configs/agent_v4/eval_scenarios_v4.jsonl) · [报告](../results/research/agent_v4/agent_v4_report.md) · [轻量清单](../results/research/agent_v4/manifest.json) · [独立断言](../tests/agent_v4/test_wave4_evaluation.py)

在仓库根目录运行。以下命令均已执行。

```sh
test ! -e databases/agent_v4/llm_usage_v4.sqlite3 && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 environments/agent/.venv/bin/python scripts/agent_v4/run_agent_v4_evaluation.py --offline-full
test ! -e databases/agent_v4/llm_usage_v4.sqlite3 && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_agent_v4_w4 -W error::FutureWarning -p no:cacheprovider -q tests/agent_v4
test ! -e databases/agent_v4/llm_usage_v4.sqlite3 && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 environments/agent/.venv/bin/python -W error::FutureWarning scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
test ! -e databases/agent_v4/llm_usage_v4.sqlite3
```

- 84 道单轮题覆盖 16 类，20 段多轮会话共 71 轮。每题在独立临时工作区中运行。题库 `__empty__` 在会话层映射为 `empty`。模型和规划器不读取评分标签。预跑中回查同车道来源行 SREC_087165，将 T004 草稿的 RDI 从 94.07 订正为 94.40。多项目场景显式指定返回的项目，前 K 名按实际候选池上限核验。
- [原生工具比较](../results/research/agent_v4/evaluation/baseline_comparison.csv)中，V2.2 底册 B0 为 6/9，V3 研究工具 B1 为 18/21，未支持的对话与业务范围逐题记录原因。B2 为 68/104，完整编排 B3 为 94/104（单轮 75/84，多轮 19/20）。按整题配对重抽 1,000 次，种子 42，B3 相对 B2 为 +25.0 个百分点，95% 区间 [+17.3, +33.7]。工具选择 155/155，参数 107/109，跨层 9/9，数值核查 111/111，多轮保持 47/48，约束编辑 14/15，组合交付 25/26。案例与关联边、五年完整轨迹和高低增长情景、错误阈值、铣刨问答与一项地区工法限定仍有缺口。
- 事后核对正式检索范围，303 条工程区间案例覆盖 2022 年 133 条、2023 年 85 条、2024 年 85 条。T014 所需的 2021 年记录和 T021 所需的稀浆封层均不在其中。保留两题未完成结果。T012、T013 在回执中有历史案例，回复未逐条列出。
- [七项验收](../results/research/agent_v4/optimization_audit/acceptance_7_cases.json)通过 7/7。全网 500 万重放为 129 个需求、21 个过渡、36 段、4,999,750 元。473 万非网格求解为 125 个需求、19 个过渡、33 段、4,726,000 元，MIP 间隙 0。两案均与台账复算相差 0 元。350 万禁 HIR 为 55 个需求、8 个过渡、18 段、1,431,750 元。1 万元不可行，最小窗口需 39,375 元。相同四轮约束下，按依赖复用与完整重算的施工段清单相同。数值错配和过期方案 4/4 被拦截，干净对照 0/1 误拦。
- V4 独立服务沿用项目级入口，为工作台提供只读别名 `/api/v4/workbench/overview`、`/api/v4/workbench/ledgers` 和 `/api/v4/workbench/ledgers/{ledger_id}`，用 `project_id` 和台账接口的 `plan_id` 定位。验收使用进程内 TestClient。473 万方案核查回复、回执、工作台和六份 CSV，9,107 次数值比对无差异。第六份取原生工作簿首张汇总表，保留原始导出接口。
- [九项泛化实验](../results/research/agent_v4/evaluation/generalizability_9_experiments.json)通过 9/9。合成 CSV 为 2 条路线、16 单元，XLSX 为 3 条路线、24 单元。两种项目工法均使用已审核母工法的规则。按四档共有的 208 个单元与工法配对计算，硬条件平均区间宽度依次为 0.107、0.273、0.273、1.000。相同 16 个单元的 PCI 共形区间均宽依次为 0.44、0.44、14.43、21.32 分。真实跨省机构数据、独立工程师盲审仍待验证。
- 全套 95 项通过（Wave 1–4 分别 44、29、14、8）。原有校验入口报告 F0 九份清单 830 项、未暴露基准 74 项、Phase A–E 分别 229、268、451、24、365 项，均无漂移。未执行真实 HTTPS 请求，未打开旧客户端账本，生产 V4 账本在离线与测试前后均不存在。
- 联调分层子集有 36 道单轮题和 8 个场景，共 68 轮。仅在另行授权的联网环境使用 `--live-llm --live-limit N`，上限为累计 240 次账本预留。模拟测试验证了临时 SQLite 的 1 次冒烟、2 次上限和报表重建。真实联调结果当前为空。单独 `--rebuild-report` 可从已有结果更新四张 SVG、300 dpi PNG、报告和清单，无须重置账本。

## 2026-12-14 Agent V4 Gate 3

[第三轮交叉审查与逐项验证](../results/research/agent_v4/cross_review/round3_final_review.md) · [F8 报告](../results/research/agent_v4/agent_v4_report.md) · [清单](../results/research/agent_v4/manifest.json)

`codex_review` 的 `review-sol` 任务 `cx_mxnak6o5_6b3c07` 原结论为 BLOCKED。本轮修复全部 7 项 P1 和 4 项 P2。出站请求在本地检查粘贴材料，局部试排沿用会话未改约束，默认挂载不可用时保留空项目与外部导入。规划器按项目校验路线与工法，遇到未知限制先澄清。已存方案及缓存命中区分当前读取与初次执行，外部项目首次试排要求填写预算。2024 年挂载预测的 11,706 个输入单元结构生效时间均未知，扣除 987 个厚度冲突后有 10,719 个使用未定年厚度。回执已披露该限制。

Wave 4 离线验收之后已存在完整的 [Live 评测](../results/research/agent_v4/evaluation/summary_metrics.json)。同题 Live 为 23/44，离线为 41/44，68 轮中成稿 7 轮、请求后回退 56 轮、纯本地 5 轮。原 F8 账本 `llm_usage_v4.sqlite3` 已有 141 条预留，139 条成功、2 条响应无效，合计 300,040 tokens。总上限 500 次中，F8 专用 240 次，工作台与 CLI 共用 `interactive_llm_usage_v4.sqlite3` 的 260 次。两个账本分别计数。已发布 Live 结果的目录拒绝完整离线覆盖，独立离线批次可指定 `--out <新目录>`。

```sh
export PYTHONPATH=.:src PYTHONDONTWRITEBYTECODE=1
export MPLCONFIGDIR=/private/tmp/road_kg_agent_v4_r3_mpl
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_agent_v4_r3_ui_final -W error::FutureWarning -p no:cacheprovider -q -o 'addopts=' tests/agent_v4/test_wave3_server_ui.py
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_agent_v4_r3_counted_final -W error::FutureWarning -p no:cacheprovider -q -o 'addopts=' -ra tests/agent_v4
environments/agent/.venv/bin/python scripts/agent_v4/run_agent_v4_evaluation.py --rebuild-report
environments/agent/.venv/bin/pytest --basetemp=/private/tmp/road_kg_agent_v4_r3fix -W error::FutureWarning -p no:cacheprovider -q tests/agent_v4
environments/agent/.venv/bin/python -W error::FutureWarning scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

- Wave 3 单跑 22 项通过。全套 116 项通过，四个 Wave 分别为 45、35、22、14 项，0 FutureWarning。临时服务与 jsdom 完成 43 个回环 HTTP 请求，覆盖无挂载启动、合成表导入、表单提交和续接。未做原生浏览器布局评估。
- 仅重建评测报告、4 组 SVG 与 300 dpi PNG 以及轻量清单。未重新跑完整离线或真实 Live 评测。八个图文件的哈希可复现，清单登记 28 项产物。原始账本、题集、评测、消融与优化审计共 21 个文件哈希、大小和修改时间与整改前一致，141 行和 JSONL 中的 `ledger_rows` 逐字段相同。
- 上游完整校验无漂移，9 份核心清单 830 项、未暴露基准 74 项、Phase A–E 各 229、268、451、24、365 项。当前证据限于软件回归和既有内部及合成实验。未启动新阶段，尚无原审查者复审结论、独立工程师盲评或真实外部路网验证。

## 2026-12-14 Agent V4 对话与预测展示修订

- [独立工作台](../app/agent_v4/)原先在桌面同时显示两个视图，进入会话和每次回复都会打开详情，普通问答也默认跳到预测页。现在默认只显示决策对话，点击研究工作台或回复中的详情入口才加载工程视图。切换保留当前单元。默认路网未绑定会话方案时使用归档方案，避免把其他会话的最新试排当作本轮结果。
- 只读回查截图中的“你是什么模型？”一轮，`deepseek-v4-flash` 的规划和成稿请求均返回成功，工程工具调用 0 次。成稿出现 `unknown_receipt`，原本地回答按“模型”套用了预测模板。原页面的“核验通过”来自回退稿的结构核验，未评价是否答题。现在[身份询问](../src/pavement_knowledge/agent_v4/planner.py)直接按运行配置回答，无需模型调用。普通问答使用[无工程声明的结构](../src/pavement_knowledge/agent_v4/llm_client.py)，可带入同模型上轮已经完成的短对话，保留出站检查，排除本地回答和工具回执。仍拦截虚构证据，界面标明回退。旧消息原样保留。
- G80 广云下行 B 车道 K83+200—K83+300 对应 `G80_GUANGYUN_DOWN_B_83200_83300`。2025 年实测 PCI 88.96，年度模型 2026 年中位数 86.48。[五年中增长情景](../data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet)从基年路况等级起算，稳定 IPCW 期望值依次为 92.03、92.98、93.17、93.07、92.80。两套模型独立计算，五年模型未输入所选方案的处治效果。[转移计算](../src/pavement_knowledge/prediction_v3_1/markov_ipcw_sensitivity.py)允许向好转移。按原训练名册的留存与分区条件，截至 2024 年的起报 PCI 在 [85, 90) 的 838 条跃迁中，617 条次年达到 90 及以上。这是未加权历史计数，不能直接当作该单元的恢复概率。中增长情景 14,090 个单元中，5,043 个在 2026—2030 年内至少有一次相邻两年期望值上升。保留全部原值，新增图上标注和解释。若要估计无养护的自然衰减，还需单独定义情景、核对养护记录并验证模型。

在仓库根目录执行的主要检查与启动命令如下。

```sh
node --check app/agent_v4/app.js
PYTHONPATH=.:src PYTHONDONTWRITEBYTECODE=1 MPLCONFIGDIR=/private/tmp/roadkg-v4-ux.7C0n649C/mpl environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider -W error::FutureWarning -q -o 'addopts=' --tb=short --basetemp=/private/tmp/roadkg-v4-ux.7C0n649C/pytest tests/agent_v4
PYTHONPATH=.:src MPLCONFIGDIR=/private/tmp/roadkg-v4-ux.7C0n649C/mpl environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
environments/agent/.venv/bin/python -B scripts/agent_v4/run_agent_v4_server.py
curl -sS http://127.0.0.1:8781/api/v4/health
```

修复前相关检查 6 项失败，修复后 V4 全套 120 项通过。临时 18781 服务禁用外部请求，通过 macOS WebKit 的 1512×960 和 390×844 视口核验首屏、身份回答、研究工作台、指定单元、返回与新会话。核查 9 份核心清单 830 项、未暴露基准 74 项及 Phase A–E 共 229、268、451、24、365 项，无漂移。经授权在 8781 端口重新启动 V4，健康检查正常，原 4 个默认路网会话、7 个试排方案可读。交互账本保持 26/260，原 F8 评价未改动。身份回答另用本机配置、临时会话与禁止外部连接的传输层复核。开放问答只做模拟传输回归，尚无新一轮真实模型效果结论。


## 2026-12-14 prediction_v3_2 潜态预测与 Agent V4 隔离接入

### 阶段范围与科学修正

1. **任务审查与方法修正（[prediction_v3_2_codex_prompt.md](../archive/legacy_docs/prediction_v3_2_codex_prompt.md)）**：针对 [antigravity_pci_forecast_prompt.md](../archive/legacy_docs/antigravity_pci_forecast_prompt.md)，补充 6 项核心方法规范：① 区分 `PCI=100` 零膨胀跨栏与正损失离散支撑，严禁把实测 `100` 等同于潜态 `100`；② 利用 1,965 条 3 年清洁非满分链的滞后一阶自协方差负部分经验锚定观测误差（$\sigma_e=2.3187$ 分）；③ 在网内采用含路线指示 + 1 km 空间块 5 折交叉拟合的稳定化 IPCW p99，留一路外推折切换为 `in_network=False` 跨路线交叉拟合；④ 前向因果状态切换滤波（严格同车道/疑似修补/同年顺序不明权重分别为 1.0/0.8/0.5，显式截断至起报年）；⑤ 养护恢复模型按 `(route_id, direction_code, reported_year, treatment_id, event_start_m, event_end_m)` 廊道工程簇聚（123 条事件记录归并为 64 个独立工程簇 / 596 单元），`TRT_NOVACHIP` 严格 0 项、混合回填 13 项 / 51 单元，严禁同类工法代填；⑥ Agent V4 严格保持 `ToolRegistryV4` 11 项工具签名与 `tool_capability_matrix.csv` 不变，外部导入项目禁止借用默认路网 `prediction_v3_2` 轨迹。
2. **独立审计（`codex_review` · `review-sol`）4 P1 + 15 P2 全量整改**：
   - 修复 `decay_model.py` 中 `y_t=100` 在网格上的后验积分边缘化、`in_network` vs 留一路 IPCW、`intervention_model.py` 廊道簇聚、`validation.py` 因果起报点组装以及 `simulator.py` `initial_summary()` 消除全部 8 个蒙特卡洛伪上升。
   - 修复 `verifier.py` 拦截 `full_5` 下 PQI 越界宣称及稀疏工法数值恢复捏造；`tools_prediction.py`/`planner.py` 拒绝历史起报年路由 `v3_2_intervention`、去除通用“微表处”自动代填、识别否定句式并透传交通情景与目标年；`tools_prediction_v3_2.py` 接入 `as_of(df, cutoff)` 防止未来证据泄漏并加入文件指纹缓存失效；`synthesis.py` 与 `app/agent_v4/app.js` 补齐增降动词校验、域外外推/供体路线披露、指定养护观测置信带、对话-工作台状态同步与 `v32Seq` 并发防护。

### 执行命令与实测结果

```sh
export PYTHONPATH=.:src MPLCONFIGDIR=/private/tmp/roadkg-mpl-v3_2
environments/agent/.venv/bin/python scripts/prediction_v3_2/run_pred_v3_2_experiments.py
environments/agent/.venv/bin/python scripts/prediction_v3_2/run_v4_acceptance.py
environments/agent/.venv/bin/pytest tests/prediction_v3_2 tests/agent_v4 tests/audits tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-v3_2-final -W error::FutureWarning
/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node --check app/agent_v4/app.js
```

- **Stage 1 实验与产物**：生成 53 份研究产物与 281,800 行 2025 起报四情景预测（14,090 运营单元，广云 654 行维持隔离，5,456 `pci_fallback` 单元 PQI 留空）；72,140,800 次自然跃迁潜态上升 0 次；2024→2025 11,052 共同端点主臂 MAE `1.9952`（持续性 `1.5124`，原年度 `1.6220`，原五年 `1.972`）、Brier `0.04384`、总体 90% 覆盖 `91.15%`、起报 `<90` 覆盖 `68.80%`；广云案例基年实测 `88.96`、滤波初值 `88.55`、2030 自然均值 `85.37`，2027 超级微表处（参考恢复率 0.780，来自 `G2518_YUNLUO=354|S51_YUNLUO=122`）`97.36`。结论：**暂不具备替换线上模型证据**。
- **离线 8 案例验收与联合回归**：[acceptance_summary.csv](../results/research/prediction_v3_2/v4_acceptance/acceptance_summary.csv) 8/8 `verification_ok=True`、`llm_calls=0`；`tests/prediction_v3_2` **30 passed in 17.26s**；全量联合回归 **163 passed in 75.23s**（`-W error::FutureWarning`）；`node --check app/agent_v4/app.js` 退出码 0。
- **界面实机验收**：通过隔离端口 `127.0.0.1:18782`（离线模式，验毕已停止）验证 `1440×900` 桌面端与 `390×844` 移动端（零横向溢出），截图已存档于 [v4_desktop_1440x900.png](../results/research/prediction_v3_2/screenshots/v4_desktop_1440x900.png) 与 [v4_mobile_390x844.png](../results/research/prediction_v3_2/screenshots/v4_mobile_390x844.png)。
- **保护清单与回滚**：9 份核心保护清单（830 项）、未暴露基准清单（74 项）与既有 LLM SQLite 账本均零漂移；线上 `8000` / `8771` / `8781` 默认归档模型未替换，回滚仅需移除隔离配置/端口并停止引用 `prediction_v3_2`。

## 2026-12-15 论文主线解耦与历史归档

项目负责人授权解除 F0 九份清单的原路径限制。迁移前检查全部 pickle 引用，记录受保护文件、目录和待移动项摘要。两次数据库占用检查均未发现打开的文件。用 `/bin/mv -n` 原样归档 233 项，覆盖 2,982 个文件、1,407,745,199 字节。实际 `results/research/` 有 46 个目录和一个隐藏文件，移出 39 个历史目录及 `.DS_Store`。保留七个主线结果目录。迁移后的文件名、大小、修改时间、inode、SHA-256 与原记录一致。

- [目录对照、映射和恢复](../archive/ARCHIVE_MANIFEST.md)记录全部原路径、目标、分类体积、57 份迁移前版本及[逐文件摘要](../archive/FILE_INVENTORY.tsv)。保留原有未提交修改，未清空或重置账本。
- [共享核心](../src/pavement_knowledge/core/)提取文件读写、哈希、清单、费用、筛查、预测与面板构造。H1/H2 和规范条款使用[运行副本](../data/operational_inputs/README.md)。旧版轨迹、比较组及基准题按归档路径读取。`data/prediction_v2/` 保留五个共享输入，`ontology/rules/verified_standard_rules_v4.yaml` 保留为规则继承与对照依据。
- [反序列化检查](../archive/pickle_references.txt)覆盖 5 份模型的 118 个引用。主线只重映射 `prediction_v2.models_v2.Features`，原文件未改写。14,090 个单元的 PCI 中位数和区间两端最大绝对差为 0。五份原始模型在隔离恢复环境下均通过标准 `pickle.load`。
- 发布清单按登记的迁移前版本核对，现行代码与输入另以[主线摘要](../configs/thesis_evaluation_v3/mainline_sha256.json)核对。Phase A 的 117 道固定检索请求重算 351 行，与原 CSV 逐字节一致。新增题目或改变召回条件需在隔离环境重新采集候选。B0/B1 显式调用时单独启动进程，208 行除耗时外与原记录一致。B2/B3 各离线试跑一题，并用原答卷验证两组、四组报告重建。

### 执行与验收

```sh
lsof -nP +D "$PWD/databases"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v4
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/agent_v4/cli_chat.py --help
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

[完整命令、AST 和 TestClient 片段与原始输出](../archive/VERIFICATION.md)已保存。首轮 8 项隔离测试误将共享规范条款作为本地路网资料拦截，修正后继续禁止读取本地 H1、H2、历史候选池与整个归档。第二轮 380 项通过。补充了现行配置损坏不能被旧副本掩盖的回归测试，最终 `381 passed in 112.98s (0:01:52)`，0 失败、0 错误、0 FutureWarning。静态扫描 126 个 Python 文件，归档导入 0 项。研究台健康、路网摘要和首页，Agent V4 健康和首页均返回 200，进程内检查无网络连接、无归档读取。

Phase E 核对 365 项，上游 A/B/C/D 各 229/268/451/24 项，现行目录 160 项，独立诊断 160 项，Agent V4 交付 28 项，历史客户端校验记录 681 项，旧 F0 九份清单 830 项，未暴露题集 74 项，均无漂移。各组存在交叉。216 个受保护文件与包入口文件的摘要、大小、修改时间及 inode 均一致，其中含 62 个 Agent V4 工作区文件、两份账本和 8 个盲评文件。环境目录未发现晚于迁移前快照的修改。外部 LLM 调用 0 次。

本次未执行训练、全量在线评测、独立工程师盲审或 Phase E 双构建。当前发布器会拒绝用变化后的清单覆盖原发布。原版复现须先在隔离目录按映射恢复，历史对照和校验仍需保留本地归档。

## 2026-12-15 归档复审整改与回归

完成三项 P1 和六项 P2 整改。[验证记录](../archive/VERIFICATION.md#九项复审整改)包含定向用例、命令行拒绝、完整校验和接口原始输出。

- A–D、PCI 诊断与独立验收回放必须使用 `--out` 或 `--out-dir` 指定独立新目录或空目录，保留相对布局。PCI Stage 1 暂存清单继承已登记的 11 条 Stage 2 源码摘要。Agent V4 重建只接受显式 `--rebuild-report --out <独立副本目录>`。15 次错误目标探测全部以退出码 2 拒绝，副本重建通过。
- 本地工作台缺少任一登记 H1/H2 文件即报错。正常载入 14,090 个单元、147 个安全复核标记，外部路网不依赖本地 H1/H2。D 的新快照核对当下工作区，历史清单才定位原件。Phase E 核验调用者指定目录的清单摘要，空代码或空输入清单均拒绝。重定位与原件登记不再跨次缓存。
- 主线清除 P0–P9 配置加载器。原版配置留在 [pre_slim](../archive/ARCHIVE_MANIFEST.md#迁移前版本副本)，供 Pred-S4、Markov 与隔离 B0/B1 使用。历史筛查参数延迟加载。两工作台可在缺少对照 YAML 时导入。B0/B1 共 208 行除耗时外与原结果一致。B2/B3 分别实际执行一题，零网络连接、零归档读取。
- 经核对仅更新对应主线文件登记，保留[复审前清单](../archive/mainline_sha256_before_review.json)及原 98 项摘要。两份补登历史清单含 30 和 40 条记录，现共 6 份 751 条。原件副本共 58 份，逐项可由 `release_path()` 定位。复查 2,982 个已移动文件与本轮 428 个保护及发布文件，摘要、修改时间、大小和 inode 均未变。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim-rework" --tb=short -W error::FutureWarning tests/prediction_v3_2/test_release_guards.py tests/agent_v4/test_wave4_evaluation.py tests/agent_v4/test_runtime_config.py tests/research_v3_ui/test_migrated_inputs.py tests/research_v3_ui/test_research_v3_ui.py::test_external_network_all_endpoints_without_local_road_data tests/thesis_evaluation_v3/test_release_integrity.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim-rework" --tb=short -W error::FutureWarning tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v4
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/prediction_v3_2/run_v4_acceptance.py --out /private/tmp/roadkg-slim-rework-audit/pci-acceptance
```

定向测试 `36 passed in 18.75s`，全量 `400 passed in 122.20s (0:02:02)`，无失败、错误或 FutureWarning。静态扫描 131 个 Python 文件发现 0 项归档导入。五个 TestClient 请求均为 200，独立 PCI 验收 8/8 通过。Phase E 原发布 365 项、现行 165 个文件、独立诊断 160 项、Agent V4 28 项、F0 830 项与未暴露集 74 项均无漂移。外部模型调用 0 次。未重新训练或运行整套科研双构建。

---

<a id="remediation-20261215"></a>
## 2026-12-15 主线 P0 与 P1 整改（Stage 0–4）

本次在现有 A–F 主线执行，包含独立 PCI 诊断，未恢复旧服务。开工前先做 Phase E 只读核验，原主线 165 项、E 核验 365 项，漂移为空。[逐文件清单](remediation_20261215_files.md)按本轮开始时的文件内容计算，排除仓库精简等既有工作区变化。

### 整改前后

| 口径 | 整改前 | 本次发布 |
|---|---:|---:|
| 严格预防候选（单元 ID 与来源行） | 388 | 388，零增删 |
| 沥青工法数 / 单元工法对 | 12 / 169,080 | 15 / 211,350 |
| 缺 L2 且 Bel_hard > 0.65 | 28,094 对 | 0 对 |
| 缺车辙深度的微表处最高 Bel_hard | 1.00 | 0.65 |
| 年度 PQI 主方案 / 原生比较组数 | Student-t / 4 | Gaussian / 5 |
| 回退组平均预警风险 / 实际事件率 | 3.7303% / 11.34% | 7.9158% / 11.34% |
| 回退组 ECE / Brier / 对数损失 | 0.076121 / 0.099378 / 0.353535 | 0.034206 / 0.102506 / 0.368501 |
| 稳定化 IPCW 五年回升路径，含起点 | 20,598 / 56,360 | 0 / 56,360 |
| 2030 年稳定化 IPCW 基准 / 中 / 高增长 | 96.9158 / 96.8405 / 96.7882 | 94.0212 / 94.0043 / 93.9931 |
| 独立诊断重车系数 | −0.257464 | +0.169201 |
| 2030 年独立诊断潜态 PCI 基准 / 中 / 高增长 | 93.6573 / 93.6928 / 93.7155 | 93.4576 / 93.4312 / 93.4143 |
| 可计价工法 / 主方案数 | 4 / 24 | 7 / 12 |
| LCCA 未处治基线出现回升 | 1,204 / 1,428 | 0 / 2,493 |
| 500 万元允许过渡方案，需求 / 过渡 / 施工段 | 129 / 21 / 36 | 191 / 43 / 61 |
| 500 万元方案支出 | 4,999,750.00 元 | 4,987,162.50 元 |
| 热再生单元 / 长度不足段 / 安排 RAP 的单元 | 87 / 5 / 0 | 5 / 0 / 5 |
| 有补测的入选单元 / 入选总数 | 129 / 150 | 234 / 234 |
| 安全信号覆盖 / 全部候选信号 | 47 / 95 | 49 / 95 |
| 相对较优贪心严格等支出，胜 / 平 / 负 | 0 / 24 / 0 | 4 / 8 / 0 |
| 七目录主线测试（复审前） | 上次登记 400 项通过 | 411 项通过，0 失败，耗时 179.55 秒 |

**Stage 0　保留基线。** [快照](../archive/pre_remediation_20261215/)包含六个阶段的报告、表格、图、原清单，两套预测数据和原主线清单与校验代码，共 150 份原文件。未复制盲评目录。[SHA256SUMS](../archive/pre_remediation_20261215/SHA256SUMS) 自身摘要为 `54fd19061f5c2c675b42b4dbe225d7f3267977069d39f76cc0cc55f98b751e1e`。150 份均与开工前原文件摘要一致。

**Stage 1　知识与补测。** [全网分流表](../results/research/knowledge_v4_1/network_triage_queues_v4_1.csv)每单元一行。严格预防候选 388 个，修复复核 86 个，仅 PCI 且 85 ≤ PCI < 90 待全检 268 个，常规监测 13,348 个。修复队列含五指标 40 个与回退 46 个。前者逐单元应用四条已审核规则，160 条规则结果中 159 条待核、1 条硬排除。回退组两队列合计 314 个需补检。分流中的常规监测保留缺测状态，不推定五项均达标。

[知识层报告](../results/research/knowledge_v4_1/knowledge_v4_1_report.md)核对 37 条规则的 127 处原文，失配 0。各工法共享适用筛查矩阵的必要观测，不增设规范阈值。核心建议或条件项缺测时保留未决质量，观测后按实际效力处理。全网 12,887 个就地热再生缺 4 项 L2 和 3 项 L3 的单元中，对同样未硬排除的 Novachip、高韧超薄均无硬支持度倒挂。超粘、UHPP、HET-P 以已审核的高韧超薄或 OGFC-10 规则类比初筛，厚度、级配和排水条件仍须设计复核。[组合补测前沿](../results/research/knowledge_v4_1/combinatorial_voi_frontier.csv)共 18 行，MILP 对计入边际路线进场费的贪心 5 胜 1 平，30 万元档持平。保留原单字段贪心。另枚举每个单元的全部检测包子集，以独立的向量化扫描逐步重算边际增益与边际费用比，六档均复现所选包、总费用和目标值。

**Stage 2　预测与诊断。** [年度验收](../results/research/prediction_v3_1/acceptance.json)原有 13 项均通过，零概率漏报为 0。2024 截止，概率校准限历史 prob 空间块，前推估计分模式映射，回退组再结合路线历史事件数。复算使用 5 条路线、20 个概率块的 970 条回退记录和 61 个事件，未与拟合或区间块交叉。2025 标签仅用于锁定后评分。2,417 个回退样本中 274 个实际低分，均值偏差缩小到 3.42 个百分点，逐单元 Brier 和对数损失较整改前上升。8,634 个运营单元具备五指标决策输入，其余 5,456 个仅用于粗筛和补检，其中 3,038 个为未见路线模式。Gaussian 与独立边际的 CRPS 约为 0.461925 和 0.461958，配对差区间跨零。原封存窗口已在早期研究解封，比较为探索性。

按 `panel_row_id`、路线、方向车道单元、起点公里块、起报年和输入模式，配对复算 103 个空间块的回放分数。下表对照整改前后同一批 v3.1 预测，区别于论文报告的跨版本 v3 对照。

| 回退组 | 2024 年起报样本 | 实际 PCI < 90 | 整改前平均风险 | 整改后平均风险 |
|---|---:|---:|---:|---:|
| 云罗 G2518 | 1,528 | 121（7.92%） | 3.73% | 10.00% |
| 广云 G80 | 343 | 125（36.44%） | 4.34% | 5.20% |
| 云罗 S51 | 546 | 28（5.13%） | 3.34% | 3.79% |

广云的历史概率块仅有 12/240 个事件。343 个回放单元均与 H1 隔离记录处于同一路线和起点公里块，直接重合的单元为 0。空间重叠提示应复核检测口径，不能据此确定偏差原因。2025 年结局未用于反调模型。将三条路线的 274 个实际低分单元与 2025 年分流表逐一对齐，PCI 无差异，237 个进入全检队列、37 个进入修复复核。广云对应 102 与 23 个。这是同年实测后的分流核对，不能当作事前预测命中。

[五年主链](../results/research/prediction_v3_1/markov_ipcw_sensitivity.csv)识别 1,858 个截止年内的疑似条带修补窗口，扣除与养护标注重合的 284 个后新增删失 1,574 个。将向好转移的概率质量并回原状态，约束行间随机序，按路线设置截距，路龄和重车斜率为 0 与 0.390687。[无约束回放](../results/research/prediction_v3_1/unconstrained_replay.csv)保留原删失口径。五种估计的每个单元均满足起点至五年非增及交通情景排序。[独立诊断](../results/research/prediction_v3_2/pred_v3_2_report.md)用带非负边界的 EM 更新，留一路只平均训练路线截距。不同交通情景按共同零增长抽样确定损失分档，避免切换分档导致逆序。70,450 个单元与时点组合中潜态和观测均值的交通逆序均为 0。潜在路况与受噪声影响的观测分开解释。

**Stage 3　决策。** [工程台账](../results/research/decision_v3/ledgers/)按四区主池和严格正域两区对照。所有 2,493 条 LCCA 路径的第 1–5 年逐点匹配中增长稳定化 IPCW。以费用原表 `word/document.xml` 从 0 起计，名称、寿命和单价分别在第 0、4、5 行，并通过 DuckDB 已审核参考价交叉核对。

| 参考 ID | 工法 | XML 表 / 列 | 原价 | 寿命 |
|---|---|---|---|---|
| CREF_013 | 超粘磨耗层 | 1 / 2 | 32元/m2左右 | 3~4年 |
| CREF_018 | UHPP 高性能排水路面 | 2 / 3 | 2cm的65~70元/m2 | 5~6年 |
| CREF_019 | HET-P | 2 / 4 | 70-75元/m2 | 6年以上，保守取 [6,6] 并保留上界开放标记 |

普通微表处缺独立严格窗口，PCI 恢复率 0.365 使用超级微表处代理。HET-P 取 0.902，基于 5 个工程簇。两者上下界同时替换后重算 `recovery_ci`。超粘和 UHPP 的 PCI 恢复率按 Novachip 取 0.62。三种新增工法的非 PCI 恢复率、进场费和最短施工长度沿用罩面情景，仍待现场核实。费用与寿命为参考值，排序和恢复估计不构成审批或因果效果。

[500 万元施工段台账](../results/research/decision_v3/ledgers/01_design_section_schedule.csv)采用参考单价上界，费用含进场与配套项目。14 段获得实体短走廊豁免，无其他短段。就地热再生唯一一段长 500 米，包含 1 个过渡单元。

| 工法 | 施工段 | 需求单元 | 过渡单元 | 短走廊豁免段 | 方案费用（元） |
|---|---:|---:|---:|---:|---:|
| 微表处 | 30 | 86 | 20 | 2 | 1,711,912.50 |
| 超粘磨耗层 | 10 | 44 | 11 | 1 | 841,875.00 |
| HET-P | 20 | 57 | 11 | 11 | 2,229,000.00 |
| 就地热再生 | 1 | 4 | 1 | 0 | 204,375.00 |
| 合计 | 61 | 191 | 43 | 14 | 4,987,162.50 |

[补测工单](../results/research/decision_v3/ledgers/04_field_testing_workorder.csv)先列入选单元必测 367 包共 206,530 元，含全部过渡单元与热再生 RAP，再列储备候选 464 包共 196,800 元。合计 403,330 元，低于 50 万元补测预算，按路线与包只收一次进场费。剩余 96,670 元。另有 3 个未入选施工且未获 A 阶段组合分配的候选仅列“待补测”，不计入 831 个有价包。普通路基 15 个无连续抗滑窗口的信号转日常局部处治复核，31 个结构专项另列。61 段均无同向重叠相邻车道候选，另用合成案例核查相邻与仅端点接触。热再生不计抗滑恢复，不享受实体短走廊豁免。冻结 v2 的 24 组原选段和支出未变，按同一工法豁免规则复算，500 万元稳健方案 78 个孤立百米中非豁免 76 个，旧连片方案 74 个中非豁免 72 个。

相同 500 万元、允许过渡且不另设支持度门槛时，严格正域对照入选 127 个需求单元与 24 个过渡单元，共 32 段，支出 4,701,875 元。两种恢复率共同取下界、上界时，四区方案分别入选 236、234 个单元，支出 4,995,287.50、4,988,787.50 元。50、100、150、200、250、500 万元六档在两种连片模式下各形成 6 个不同的方案。旧 v2 没有的预算档不作历史匹配。

**Stage 4　研究台、论文评价与 Agent 兼容。**

- [研究台审计](../results/research/ui_audit_v3/ui_audit_v3_report.md)核对 211,350 个筛查组合、14,090 个 PCI、8,634 个 PQI、16 个主解及路线限额解、12 档历史统计。SMAA-2 三套矩阵逐格最大绝对差为 0。jsdom 与原生 Canvas 完成 33 项渲染及交互检查，axe 通过 27 条，违规 0 条，55 组颜色另验。临时本地服务的 6 份台账下载摘要与发布文件一致，并检查了 5 张导出的 SVG 预览。原生浏览器在本机沙箱中不可用，未验证实机视口、原生模态与读屏器。
- [论文报告](../results/research/thesis_evaluation_v3/thesis_evaluation_v3_report.md)含九项实验、1,367 条统计记录、六幅图的 SVG 与 300 DPI PNG。314 个标签未检测到重叠，缺字告警为 0，文字最小对比度为 5.19∶1。[等支出凭证](../results/research/thesis_evaluation_v3/strict_equal_spend_certificates.csv)覆盖六档预算、两种过渡模式、三个对照，共 36 份。独立按原单元重组各段，复核同车道连续性、过渡位置、短段豁免、优先承诺、路线限额、支出与目标。相对两种贪心中得分较高者，同预算上限 7 胜 5 平，以上述贪心实际支出为上限 6 胜 6 平，严格等支出 4 胜 8 平，均无负。预算点相关，且目录、约束和预算网格已变，不能把新旧胜场差直接解释为算法净增益。
- 最终版 E 在独立暂存目录完成两次独立构建，18 份统计、图表和报告逐字节一致。发布清单与暂存结果摘要一致。发布后另一次回放在第二次构建中断，未计作通过。复审阶段仅作只读验证。原空白专家包独立核对 8 份文件，保持整改前题面和排程，两个轨道 60 对与 14 对资料未由专家评分。原包不构成本次方案的盲评结果。论文如需对新版方案作独立验证，需要另行授权、独立制卷及两位工程师评阅。
- [独立 PCI 的 Agent 验收](../results/research/prediction_v3_2/v4_acceptance/acceptance_summary.csv)发布验收、决策重算后验收与最终登记后验收均为 8/8，外部模型调用 0 次。三轮摘要逐字节相同，逐案回执仅有 7 个会话标识与两类耗时不同。旧缓存保留，载入时在内存应用本轮校准和区间参数。逐单元核对 14,090 个预测的 9 列，含区间、风险、工程角色与 Copula，数值、标识和缺失位置全部一致。历史 Agent V4 结果仍与旧台账绑定，未重做外部模型实验。
- 对受保护文件做开工前后逐文件 SHA-256 和修改时间比对，331 份均未变。其中 8 份专家文件、51 份 Agent 结果目录文件（28 项正式登记）、60 份 Agent 工作区文件、58 份精简前归档、130 份原始资料和 10 份规范。9 份 F0 清单共 830 项、6 份历史客户端清单共 751 项均无漂移，原备份 150 份全数复核。

**纠正一次合成试验的覆盖缺口。** 首次 E 专项为 32 通过、1 失败，首次联合测试为 410 通过、1 失败，均为 `test_published_portable_release`。扩展四区后，原 72.1 万元合成预算下虽有 18 个可行过渡选项，但没有任何一个进入最优方案。保留原断言，核对几何及预算后，仅将 E 合成迁移试验的最高预算改为 120 万元。纯候选和允许过渡分别支出 1,199,118.75 与 1,199,625 元，后者实际选入 3 个过渡单元。缩小并改名的 72 单元独立合成路网也通过，含 4 个过渡单元。真实路网、两档较低合成预算、合成几何与盲评材料均未改变。与初次 E 双构建逐项比较，18 份输出中只有合成迁移审计变化。

### review-astra 复审与离线复核

复审编号为 `cx_mxnq9fkp_fcafee`。本次只处理以下五项 P1。与复审开始时的逐文件快照相比，`results/research/` 下 199 份文件及其路径均未变化。未重建 A–E，未改写原 Agent V4 评测批次、项目或账本。

| 事项 | 修复与复核 |
|---|---|
| 整改前快照 | [归档忽略规则](../archive/.gitignore)将本地快照排除出 Git。150 份原件全部通过校验，连同 `SHA256SUMS` 共保留 151 份。逐文件检查的未跟踪条目由 151 降至 0。 |
| 证据截止年 | [历史查询](../src/pavement_knowledge/agent_v4/tools_prediction_v3_2.py)按首次可见年份筛选事件，屏蔽晚出的车道、方向及冲突年份。有截止年时不返回可能混入回填的两列原始文本，已按年处理的记录仍见 `historical_metrics`。云罗 `G2518_YUNLUO_DOWN_B_310800_310900` 截至 2022 年的跃迁不含 `MEVT_00027` 或 2024 年首见标记，查至 2024 年可见。 |
| 离线对账 | [审计脚本](../scripts/agent_v4/evaluation_audit.py)显式指定离线模式。工作台接口只提供前 1,000 行，后续行从同一方案的原台账补齐，再与导出文件严格逐行比较。单元追溯按 C 配置的四个准入区核查。 |
| 方案与缓存版本 | [工作区](../src/pavement_knowledge/agent_v4/workspace_manager.py)核对 A、B、独立 PCI、C 四份发布清单以及决策配置和工法目录的摘要。组合摘要用作挂载项目的输入版本、缓存键组成部分和方案子目录名。旧会话须新建，旧目录保留在原处，不会被识别为当前方案。 |
| 核验后发布 | [会话编排](../src/pavement_knowledge/agent_v4/orchestrator.py)先在[独立暂存目录](../src/pavement_knowledge/agent_v4/plan_ledgers.py)核对回执、快照和台账，通过后以同卷重命名发布。待核和被拒方案都不会出现在工作台列表或被解析为最新方案。回归测试覆盖核验前不可见、拒绝后保留前案及成功重试。 |

**隔离运行结果。** 临时的会话、项目、SQLite 和导出目录均位于仓库外。调用 `generalizability()` 与 `optimization()`，阻断外部 HTTP 传输并限制 SQLite 路径。泛化检查 9/9、优化验收 7/7、回执核验探针 5/5 均符合预期，外部 HTTP 请求和 LLM 调用均为 0。泛化检查包括合成路网，未证明真实外部路网精度。另在独立临时目录重跑 PCI 诊断的 Agent 验收，8/8 均通过，所有案例的 `llm_calls` 均为 0，汇总 CSV 与原发布版逐字节一致。

| 预算 | 需求单元 | 过渡单元 | 施工段 | 支出（元） |
|---|---:|---:|---:|---:|
| 500 万元 | 191 | 43 | 61 | 4,987,162.50 |
| 473 万元 | 187 | 42 | 60 | 4,722,662.50 |

500 万元离线求解的选段、单元及工法与本轮 Phase C 完全一致。473 万元方案的六张表依次为 60、95、78、831、1,543、13 行。回复、回执、工作台与台账共进行 9,909 次数值核对，差异 0。500 万元归档方案的第 05 表另有 1,548 行，已逐行核对施工段和验收项目。

**独立诊断与当前代码分别核验。** 原 PCI 诊断清单登记了当时的 Agent 适配器。[原件](../archive/pre_p1_20261215/src/pavement_knowledge/agent_v4/tools_prediction_v3_2.py)按该清单的 `stage2_code_sha256` 核对，SHA-256 为 `cc590824804f8ea844331460c26c17efc364b1e8f0c885c0ed0571a50310381e`。当前实现另按主线清单核对。模拟篡改任一版本均会导致校验失败。复审只更新主线清单中 4 份 Agent 源码、1 份审计脚本和 4 份测试的摘要。原有发布摘要、目录范围和历史输入映射不变。项目接续文档不在现行代码目录清单内，仅列 E 的发布摘要。

**测试顺序问题。** 首次按 Agent V4、独立 PCI、论文评价的顺序运行，203 项通过，1 项失败。Agent 报告测试修改了 Matplotlib 的全局刻度颜色，导致论文热图色条上的 5 个刻度标签沿用了 Agent 颜色。临时 SVG 与发布版逐行对照定位到这 5 处差异。用 [rc_context 隔离测试绘图设置](../tests/agent_v4/test_wave4_evaluation.py)，保留论文图表的逐字节断言和所有发布原件，再按原顺序复测。

**留给 Phase F 的复审事项。** 后续按原复审记录分别复核 planner 的任务规划与参数传递、synthesis 的答案与证据对应、metrics 的统计口径和分母、live-eval 的真实调用与评测隔离。本轮没有改动这四项实现，也没有用离线结果替代真实模型评测。

### 测试与版本登记

复审后的三目录定向联合执行结果为 **204 项通过，0 失败，耗时 136.90 秒**。其中 Agent V4 131 项、独立 PCI 诊断 40 项、论文评价 33 项。下表为五项复审修复前的七目录成绩，两次运行有重叠，数量不相加。

| 测试目录 | 复审前单独运行通过数 | 单独运行耗时（秒） |
|---|---:|---:|
| [tests/knowledge_v4_1](../tests/knowledge_v4_1/) | 79 | 9.37 |
| [tests/prediction_v3_1](../tests/prediction_v3_1/) | 47 | 6.96 |
| [tests/prediction_v3_2](../tests/prediction_v3_2/) | 40 | 20.95 |
| [tests/decision_v3](../tests/decision_v3/) | 56 | 7.20 |
| [tests/research_v3_ui](../tests/research_v3_ui/) | 31 | 12.05 |
| [tests/thesis_evaluation_v3](../tests/thesis_evaluation_v3/) | 33 | 18.82 |
| [tests/agent_v4](../tests/agent_v4/) | 125 | 117.49 |

复审前七目录一次性联合执行结果为 **411 项通过，0 失败，耗时 179.55 秒**。主线登记 166 项，独立诊断 170 项，Agent V4 登记 28 项。E 直接核验 376 项，分为 340 份输入、18 份代码与配置、18 份当前输出，另核冻结专家包 8 份。主线与 E 均为 `drift=[]`，全程未调用外部模型。

| 发布目录 | 整改前清单 SHA-256 | 当前清单 SHA-256 |
|---|---|---|
| [knowledge_v4_1](../results/research/knowledge_v4_1/manifest.json) | `fb90bae5761ad4d9c5139e8235fff5d2cace9f4321fad7ce2851ae493af49f88` | `ac79be2348c2390f5460f422c28ed2b7438e8639c5dcac33b7d19055e1dc4f6f` |
| [prediction_v3_1](../results/research/prediction_v3_1/manifest.json) | `8fd5bbfa938ff91a6b592d8d07d7266792b73500f65830e28c6a93ad12f63cf6` | `55267e499de29351c15eb8f4a19b5962df0a224a9aef4ea9ebb2c5fe10a682a7` |
| [prediction_v3_2](../results/research/prediction_v3_2/manifest.json) | `2296747f4499c1953ce60ab5bd6deb47c1a6d5421d6e80c47f93dc75141a2d78` | `65b3cdc810df30ac29b880b91583e06d1b87d67f16b5dbc384f9bf040bcd10dd` |
| [decision_v3](../results/research/decision_v3/manifest.json) | `2d52d5ab0873cef4c59f8652b353a7961b73d905d22bccada375967fc660f573` | `4c844f79ffebdbf87724b6e819497c5b60c800d9cf18e407d6f66b0684afde1a` |
| [ui_audit_v3](../results/research/ui_audit_v3/manifest.json) | `ff7dd9baf4649fcf0d850bb917930d729b7f5881e7c3bc064ac958eae4a4059e` | `8fee16495f30b8b7d248d86d87b161ef612780a0121e648dda3b42e882c2bd69` |
| [thesis_evaluation_v3](../results/research/thesis_evaluation_v3/manifest.json) | `675fdc1b204cae96cd27f2178d5187eedc33cfb4935530b4702fefc174258d9a` | `a67e4c96e85dbdf4a5754db91d3e1f30ccffea7d7d4ff16f8eea588d4fa5f95c` |

[主线清单](../configs/thesis_evaluation_v3/mainline_sha256.json)的 SHA-256 为 `abc852132e6d43c57af713139de10da5a81f97dc100d2b696837601c2081593d`，与[核验入口](../src/pavement_knowledge/core/manifests.py)中的 `LOCK_SHA256` 一致。另见[完整文件差异清单](remediation_20261215_files.md)。既有历史交付保持原样。研究结果目录沿用仓库的 Git 忽略规则，清单按本地文件内容核对。本轮未提交或推送。

### 实际执行命令与发布方式

在仓库根目录运行。下列 `W` 是本轮临时目录。以 `"$W/…"` 调用的 Python 脚本是本次独立核验和发布用的临时工具，未作为主线运行依赖。复查已登记版本可直接运行[接续速览](../PROJECT_CONTEXT.md)中的两条命令。重算时为每个 `--out` 指定独立空目录。

```sh
W=/private/tmp/roadkg-remediation.EdOkMe
roadkg_python() {
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl environments/agent/.venv/bin/python -B "$@"
}
roadkg_pytest() {
  roadkg_python -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning "$@"
}

roadkg_python scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
roadkg_python "$W/snapshot.py" backup
(cd archive/pre_remediation_20261215 && shasum -a 256 -c SHA256SUMS)
roadkg_python scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py --out "$W/a3"
roadkg_python "$W/promote.py" a3 knowledge_v4_1
roadkg_pytest tests/knowledge_v4_1
roadkg_python scripts/prediction_v3_1/run_pred_v3_1_experiments.py --verify-replay --out "$W/b2"
roadkg_python "$W/promote.py" b2 prediction_v3_1
roadkg_python "$W/register_releases.py" knowledge_v4_1 prediction_v3_1
roadkg_pytest tests/prediction_v3_1

roadkg_python scripts/prediction_v3_2/run_pred_v3_2_experiments.py --out "$W/pci2"
roadkg_python "$W/promote.py" pci2 prediction_v3_2
roadkg_python scripts/prediction_v3_2/run_v4_acceptance.py --out "$W/v4final"
roadkg_python "$W/accept32.py" v4final register
roadkg_pytest tests/prediction_v3_2

roadkg_python "$W/update_pins.py" C
roadkg_python scripts/decision_v3/run_decision_v3_pipeline.py --verify-replay --out "$W/c4"
roadkg_python "$W/promote.py" c4 decision_v3
roadkg_pytest tests/decision_v3
roadkg_python scripts/prediction_v3_2/run_v4_acceptance.py --out "$W/v4post"
roadkg_pytest tests/research_v3_ui > "$W/test-d2.log" 2>&1
roadkg_python "$W/d_before.py"
runtime="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node"
PATH="$runtime/bin:$PATH" NODE_PATH="/private/tmp/road_kg_ui_checks/deps/node_modules:$runtime/node_modules" roadkg_python scripts/audit_research_v3_ui.py --before "$W/d-before.json" --ui "$W/test-d2.log" --out "$W/d2"
roadkg_python "$W/promote.py" d2 ui_audit_v3
roadkg_python "$W/register_releases.py" decision_v3 ui_audit_v3
roadkg_python "$W/update_pins.py" E

roadkg_python scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-replay --out "$W/e2"
roadkg_python "$W/certify_e.py" "$W/e2/results/research/thesis_evaluation_v3"
roadkg_python "$W/promote.py" e2 thesis_evaluation_v3
roadkg_python "$W/reseal.py"
roadkg_python "$W/reseal.py" publish
roadkg_python scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
roadkg_pytest tests/agent_v4

# 修复合成试验覆盖缺口后重新独立构建、核对并发布
roadkg_python "$W/reseal_e3.py" preflight
roadkg_python scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-replay --out "$W/e3"
roadkg_python "$W/certify_e.py" "$W/e3/results/research/thesis_evaluation_v3"
roadkg_python "$W/reseal_e3.py" stage
roadkg_python "$W/promote.py" e3 thesis_evaluation_v3
roadkg_python "$W/reseal_e3.py"
roadkg_python "$W/reseal_e3.py" publish
roadkg_python scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
# 以下额外回放未完成，未计入通过的暂存双构建
roadkg_python scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-replay
roadkg_pytest tests/thesis_evaluation_v3
roadkg_pytest tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v4
roadkg_python scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
roadkg_python "$W/snapshot.py" check
roadkg_python "$W/audit_preserved.py"
```

上述命令按阶段归组，列出形成最终版本的运行。备份命令仅作记录，已有快照时只执行下一行的校验。诊断层在首轮 B 双构建后重算，后续修正仅 PCI 时热再生的 L1 共同观测，重新发布 A 并沿链重算 B、C、D、E。两轮 B 的 27 份输出摘要逐项相同，差异限上游清单与代码证据。诊断层实际依赖的 B 输入摘要未变。早期 E 暂存尝试遇到主线登记更新，完整性检查拒绝发布。上游和登记稳定后从空目录重新构建。首次完整测试暴露合成场景覆盖缺口后，主动中止该中间版的额外回放，保留两次已完成的构建作为对照，对修正后的最终版在独立目录完成双构建。发布后额外回放未完成，复审未重跑该命令。

发布时先核对清单、目录内实际文件集、每个源与目标摘要，逐文件替换清单声明的变化项，保留未变文件。D 的运行前快照取 A、B、C 清单，H1、H2、H3 对照输入，四项研究配置、审核规则、两份锁和 DuckDB，共 14 份。E 将当前统计协议与原盲评协议分开，冻结表单的身份、空白及 8 份摘要由原 E 清单独立约束。构建目录一旦带有 `blind_pack` 就拒绝发布，默认回放只对照现行版本。诊断旧图中的 2 张历史截图登记为历史输入，不充作本轮截图。

额外核对在本地临时服务上进行。先在单独终端执行第一行，另一个终端沿用上述环境和 `W`、`runtime` 变量。服务测试结束后已关闭。

```sh
roadkg_python scripts/research_v3_workbench.py --host 127.0.0.1 --port 53832
roadkg_python "$W/live_ui_api.py"
PATH="$runtime/bin:$PATH" NODE_PATH="/private/tmp/road_kg_ui_checks/deps/node_modules:$runtime/node_modules" UI_SMOKE_PREVIEW="$W/ui-preview" "$runtime/bin/node" tests/research_v3_ui/render_smoke.mjs http://127.0.0.1:53832/research_v2/
```

只读交叉检查和追溯使用了以下临时脚本。所有对照均取自当前登记版及开工前快照。

```sh
roadkg_python "$W/verify_greedy.py"
roadkg_python "$W/validate_calibration.py"
roadkg_python "$W/score_fallback.py"
roadkg_python "$W/verify_engineering_sources.py"
roadkg_python "$W/check_release.py"
roadkg_python "$W/check_decision_completeness.py"
roadkg_python "$W/verify_frozen.py" published
roadkg_python "$W/verify_d.py"
roadkg_python "$W/compare_acceptance.py"
roadkg_python scripts/prediction_v3_2/run_v4_acceptance.py --out "$W/v4sealed"
roadkg_python "$W/compare_sealed_acceptance.py"
roadkg_python "$W/runtime_parity.py"
roadkg_python "$W/certify_e.py"
roadkg_python "$W/verify_links.py"
```

### 复审后的定向验证命令

以下命令沿用上文的 `roadkg_python`、`roadkg_pytest` 与临时目录 `W`。临时审计只运行 [evaluation_audit.py](../scripts/agent_v4/evaluation_audit.py) 中的本地检查，未启动完整的历史基线或真实模型评测。

```sh
roadkg_python "$W/final-p1/offline_audit.py"
roadkg_python "$W/final-p1/reseal.py" publish
roadkg_python scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
roadkg_pytest tests/agent_v4 tests/prediction_v3_2 tests/thesis_evaluation_v3
roadkg_python scripts/prediction_v3_2/run_v4_acceptance.py --out "$W/final-p1/v4"
cmp results/research/prediction_v3_2/v4_acceptance/acceptance_summary.csv "$W/final-p1/v4/results/research/prediction_v3_2/v4_acceptance/acceptance_summary.csv"
roadkg_pytest --collect-only tests/agent_v4 tests/prediction_v3_2 tests/thesis_evaluation_v3
(cd archive/pre_remediation_20261215 && shasum -a 256 -c SHA256SUMS)
git --no-optional-locks status --short --untracked-files=all -- archive/pre_remediation_20261215/
roadkg_python "$W/final-p1/install_docs.py" publish
roadkg_python "$W/audit_preserved.py"
roadkg_python "$W/snapshot.py" check
roadkg_python "$W/inventory.py"
roadkg_python "$W/final-p1/links.py" --live
roadkg_python scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

如需在新的临时目录独立复核本次离线审计，可在仓库根目录沿用同一 Python 环境和函数，执行以下命令。仅用进程内的测试客户端，两个应用工厂都显式使用离线模式。

```sh
roadkg_python - <<'PY'
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from scripts.agent_v4.evaluation_audit import generalizability, optimization

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    out = root / "out"
    case7 = generalizability(root / "external", out)
    cases, probes = optimization(root, out, case7)
    checks = json.loads((out / "evaluation/generalizability_9_experiments.json").read_text())
    assert checks["passed"] == checks["total"] == 9
    assert len(cases) == 7 and all(c["passed"] for c in cases)
    assert all(p["on_accept"] == p["expected_accept"] for p in probes)
    print(cases[5]["numeric_comparisons"], cases[5]["numeric_mismatches"])
PY
```

<a id="unified-env-20261215"></a>
## 2026-12-15 统一 Python 环境

经项目负责人确认，根环境、Agent 环境和旧嵌入环境合并为根目录 `.venv`。使用 Python 3.12.16、uv 0.13.14，统一安装三者合计 113 个不同的包。版本冲突沿用已验证的 Agent 主线版本，含 PyTorch 2.15.0 和 NumPy 2.5.5。保留 Transformers 4.57.3、SentencePiece 0.2.2 和原根环境的 orjson。根项目默认安装预测依赖，原先的 `--extra prediction` 已不需要。Apple Silicon 实机补装 Homebrew `libomp` 23.1.7 后，LightGBM 4.7.0 可直接导入。

合并前先核验 Phase E。新配置在临时项目锁定并安装后，再从仓库根目录用新锁创建环境。两份旧锁的原字节与配套源码、清单保存在 [pre_unification_20261215](../archive/pre_unification_20261215/)。归档的 19 个文件与提交 `2e726b9` 一致。原根锁的 SHA-256 为 `d37737a8cbc451d1ce50f4c46b37e7f80b44d9dc39183c6f8232389703aa3f84`，原 Agent 锁为 `8f00df4ce5066f721f87b664ee8c25f60124039d754254aa159c22f9aa135c3b`。当前根锁为 `40b7556845d1021c5e2d285d854d424349ebd4ff0193df50f4397a83b9d466c4`。

历史发布按原摘要读取归档文件。新回放记录当前根项目配置与锁。更新主线清单前逐项审阅合并涉及的代码差异，新增 `.python-version`、`pyproject.toml` 和 `uv.lock` 三个主线输入。新增测试分别模拟旧锁、新锁和项目配置被篡改，确认核验会拒绝。历史交付清单、原始数据、模型、账本和盲评材料均未重写。

在仓库根目录执行以下核验。安装与检查使用临时 uv 缓存，依赖就绪后可离线运行。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
uv lock --check --offline
uv sync --locked --offline
uv sync --locked --check --offline
uv pip check --python .venv/bin/python --offline
.venv/bin/python -B scripts/agent_v4/cli_chat.py --help
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v4
.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

- 七目录联合测试通过 418 项，耗时 184.92 秒。主线 169 项、独立诊断 170 项、Phase E 376 项、历史 F0 九份清单 830 项及未暴露基准 74 项均通过。Phase E 清单摘要保持 `a67e4c96e85dbdf4a5754db91d3e1f30ccffea7d7d4ff16f8eea588d4fa5f95c`。
- 用两个本地 BGE 模型对同一组短文本做离线推理，迁移前后 CPU 编码与重排的最大绝对差分别为 1.20×10⁻⁷、5.96×10⁻⁸。新环境用 MPS 成功生成两条 1,024 维归一化向量并完成重排。该检查只覆盖运行兼容性。
- 研究台健康接口和路网元数据、Agent V4 健康接口均由进程内测试客户端验证为 HTTP 200。Agent 使用临时项目、会话、账本及离线模式，外部模型调用为 0。未启动常驻服务。

<a id="agent-v4-pro-20261215"></a>
## 2026-12-15 Agent V4 五年预测参数修复与 Pro 思考模式

- 原问题“未来五年衰减最快的路段有哪些？”触发了两类无效参数。养护决策情景 `Scenario-Full` 被当作交通增长情景，单元排名又被误写为 `aggregate_by=segment`。修改前 4 个定向回归用例均未取得回执。
- [工具注册表](../src/pavement_knowledge/agent_v4/registry.py)为 11 个工具生成参数 Schema。[编排器](../src/pavement_knowledge/agent_v4/orchestrator.py)在执行前检查类型、枚举和查询范围。存在对应本地预测计划时，单独校正错误的情景和聚合方式，保留方向、阈值和返回数量。包络均值可按路线或方向聚合，单元排名仍取 `rapid_decay`，按起点 PCI 减目标年稳定化 IPCW PCI 降序排列。原有预测算法与发布数据未变。
- 工作台与 CLI 从 [interactive_llm](../configs/agent_v4/agent_v4.yaml) 读取 `deepseek-v4-pro`，按[官方思考模式说明](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)设置 `thinking.type=enabled` 和 `reasoning_effort=high`。单次输出上限为 16,384 tokens，读取超时为 180 秒。只解析最终 JSON，原始思维链不写入会话、账本或后续请求。评测仍使用独立模型配置与额度，未修改 `.env` 或任何已有账本。
- 在临时会话、项目和账本中用模拟传输回放两次错误参数。HTTP 接口两次均返回 200，重开服务后会话可读。浏览器分别点击首页和侧栏的五年预测入口，两次均显示 Pro、1 次工具调用和有效回执。全网中增长情景覆盖 14,090 个运营单元，2030 年前 20 个单元与直接查询结果逐项一致。外部模型请求为 0，未验证真实服务的时延、计费或回答质量。
- [修复前清单与校验代码](../archive/pre_agent_v4_pro_20261215/)与提交 `ec76cdd` 逐字节一致。审阅 7 份变更后更新主线登记，旧版发布和全部历史摘要保持不变。修改前后 Phase E 核验输出逐字节相同，主线 169 项、独立 PCI 诊断 170 项、Phase E 376 项、历史 F0 九份清单 830 项和未暴露基准 74 项均无漂移。
- 定向测试 16 项全部通过。七目录联合测试共 429 项全部通过，耗时 181.69 秒。工作台使用新配置需重新启动 8781 服务。真实 Pro 的调用费用和等待时间仍需在日常运行中观察。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v4/test_wave2_orchestrator.py tests/agent_v4/test_wave4_evaluation.py -k "live_five_year_shortcut or live_forecast_repair or model_tool_contract or invalid_model_parameter or valid_forecast_plan or mock_deepseek_json_repair or mocked_live_cumulative or discussion_has_no_evidence or identity_uses_runtime or truncated_thinking" -v
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v4 -v
.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-v4-tracing-20261215"></a>
## 2026-12-15 Agent V4 交互追踪

**配置**　工作台和 CLI 启动时读取项目根目录的 `.env`，同名进程环境变量优先。按[配置示例](../.env.example)填写 `LANGSMITH_API_KEY`、`LANGSMITH_ENDPOINT`、`LANGSMITH_AGENT_ID` 和 `LANGSMITH_AGENT_ENVIRONMENT`，设置 `LANGSMITH_TRACING=true` 后启动。可选 `LANGSMITH_WORKSPACE_ID` 用于指定工作区。使用旧式项目名时移除两个 Agent 字段，改用 `LANGSMITH_PROJECT`。设置 `LANGSMITH_TRACING=false` 并重启即可关闭。离线、临时数据库和注入评测客户端默认不创建追踪客户端。

**查看一次对话**　在 LangSmith 中选择对应 Agent 和环境，打开带 `agent-v4` 标签的 `AgentV4.chat`。排查真实使用情况时排除 `smoke-test`。按会话 ID 的 SHA-256 摘要聚合同一会话的多轮请求。展开各阶段可查看耗时、模型请求结果与 token 数、工具名称、执行模式和缓存复用。工具失败或模型请求失败会标记在子记录。根记录的 `verified` 表示最终答复是否通过本地核验。若 `draft_rejections` 有记录且 `llm_mode=offline`，模型草稿已被退回，最终使用本地答复。仅凭 `verified=true` 无法判断模型草稿是否通过。

**数据边界**　[手动追踪](../src/pavement_knowledge/agent_v4/tracing.py)通过 [LangSmith RunTree](https://docs.langchain.com/langsmith/annotate-code) 发送选定字段。保留对 LangGraph 自动追踪的禁用，不发送对话原文、提示词、推理内容、工具参数、回执正文、原始会话 ID 或异常文本。追踪异常记录类型，保持对话原有返回或异常。关停时等待后台上报，超时或断网可能丢失记录。外部模型用量仍以隔离的本地账本为准。

**验收**　追踪专项测试 5 项通过，Agent V4 与 Phase E 联合测试 181 项全部通过，耗时 133.62 秒。使用临时会话、项目和账本，通过 FastAPI 测试客户端运行两轮独立的模拟对话。每轮调用一次实际的本地知识检索和三次模拟模型传输，真实 DeepSeek 请求为 0。LangSmith 远端回读每轮 11 条记录，输入均为空，抽查标记文本、会话标识和密钥均未出现在记录中。正常样例与故意引用不存在证据的样例均通过最终核验，后者记录了 `draft_rejections=["unknown_receipt"]` 和 `llm_mode=offline`。两轮均标记为 `smoke-test`、`mock-llm`，其模型时延和 token 数仅供链路测试。

[接入前清单与校验代码](../archive/pre_langsmith_20261215/)与提交 `7e88b5d` 对应文件逐字节一致。经审阅登记两份修改和两份新增代码或测试。Phase E 核验输出仅主线文件数从 169 变为 171，独立诊断 170 项、Phase E 376 项、历史九份 F0 清单 830 项及未暴露基准 74 项均通过，漂移为空。未更改历史实验、模型、生产账本、环境及依赖锁。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v4/test_tracing.py -v
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v4 tests/thesis_evaluation_v3 -v
.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-f51-f52-20261215"></a>
## 2026-12-15 Agent F5.1 与 F5.2 离线验收

[实施计划](agent_v5_orchestration_plan.md)第 2.5 节对应的编排和证据核验已在独立 V5 包中实现。日常入口仍为 V4。测试使用临时项目、会话、账本、模拟 HTTP 与本地追踪替身，真实模型请求为 0。尚未执行 F5.3、在线效果评测或工作台切换。

**对话与证据**　每轮保存有界脱敏摘要，指代和工程约束分开维护。独立身份查询不调用模型，普通对话和澄清走单次决策，证据已足的工具请求直接进入成稿。按注册表裁剪工具，用相同的紧凑 JSON 编码统计 UTF-8 字节。默认项目保留全部 11 个工具，契约从 11,724 字节降到 2,728 字节，减少 76.73%。空项目仅保留知识检索，契约为 82 字节。此处统计工具定义，不含消息、回执和答复格式。证据按相关性、范围、审核状态和原文锚点分级。程序按回执路径填值，单独记录初稿拒绝原因、修复次数和最终来源。

**方案一致性**　LangGraph 只持久化已完成轮次。在目录发布前记录待发布方案及目录标识，按已提交的会话检查点判断是否保留新方案。故障注入覆盖发布失败、写检查点失败，以及子进程在 SQLite 提交前和提交后直接退出。重启后核对预算、活动版本、历史、快照和台账。提交前失败保留旧方案，提交后退出保留新方案。未做整机断电实验。

**本步文件**　下列 15 个文件为本步新增，另更新本记录和 [PROJECT_CONTEXT.md](../PROJECT_CONTEXT.md)。

- `src/pavement_knowledge/agent_v5/` 下的 `__init__.py`、`config_v5.py`、`state_v5.py`、`workspace_v5.py`、`llm_client_v5.py`、`planner_v5.py`、`orchestrator_v5.py`、`evidence_selector.py`、`verifier_v5.py`、`repair_v5.py`、`tracing_v5.py`。
- `tests/agent_v5/` 下的 `conftest.py`、`test_context_and_planner_v5.py`、`test_evidence_verifier_repair_v5.py`、`test_isolation_and_security_v5.py`。保留 F5.0 的 `test_v4_baseline_repro.py`。

**验证结果**　V5 共 94 项通过，0 失败，耗时 16.56 秒，含 9 项 F5.0 基线。V4 共 146 项通过，0 失败，按指定条件排除 1 项封存检查，耗时 110.67 秒。V4 数据库目录下 69 个文件的路径、大小、修改时间与 SHA-256 均与启动前一致。V4 的 28 个 Python 源文件与主线清单逐一匹配。原有 README 和环境文件摘要不变。

**发布限制**　Phase E 的 `--verify-only` 仍在主线清单处报告差异。开始时有 6 个 F5.0 文件未登记，结束时另有本步 15 个新增文件，共 21 项。差异中没有已登记文件。未改动清单、信任锚或冻结资产，未提交或推送。清单登记留待主责方逐项复核。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v5 -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v4 -k "not test_diagnostic_and_current_agent_adapters_are_both_sealed" -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-f53-20261215"></a>
## 2026-12-15 Agent F5.3 工作台与双版本对照

**入口与回退**　V5 独立运行于 [8782 工作台](http://127.0.0.1:8782/agent_v5/)，服务和 CLI 均默认 `live / pro`。日常仍用 [8781 V4](http://127.0.0.1:8781/agent_v4/)，本轮未切换或停止该服务。V5 按模式和配置分别建立运行实例，同一实例组共用 `databases/agent_v5/checkpoints_v5.sqlite3` 和 `interactive_llm_usage_v5.sqlite3`。显式选择 Offline 可本地处理当前轮次。表单试排通过核验后发布方案并写入会话检查点，不增加虚构对话。导出旧版报告不会切换活动方案。停止 V5 即可回到原入口。仅当 V4 已停止时，才需用下方回退命令重启 V4。

**本步文件**　按本轮启动时的工作树计，新增 8 个、修改 8 个源码、测试或文档文件。

- 新增 `src/pavement_knowledge/agent_v5/server_v5.py`、`app/agent_v5/{index.html,app.js,styles.css}`、`scripts/agent_v5/{run_agent_v5_server.py,cli_chat.py,run_agent_v5_evaluation.py}` 和 `tests/agent_v5/test_tracing_server_cli_v5.py`。
- 修改 `src/pavement_knowledge/agent_v5/{orchestrator_v5.py,state_v5.py,llm_client_v5.py,repair_v5.py,tracing_v5.py}`、`scripts/agent_v5/inspect_langsmith_traces.py`、`PROJECT_CONTEXT.md` 和本记录。保留本轮之前的工作树改动。

**交互验证**　使用空闲端口、临时状态和真实 Uvicorn HTTP 请求重放 D01。表单发布 500 万元方案后，连续询问身份和其他配置，均未调用工具或模型，方案与约束不变。随后改为 400 万元，只重算 MILP，其他约束保持不变。已核对 6 张台账的下载、预算工作表、报告版本与 HTML 预算进度，并验证跨源提交返回 403。见 [HTTP 记录](../results/research/agent_v5/f53_20261215_01/workbench_http.json)。使用 [jsdom 与本地 HTTP](../results/research/agent_v5/f53_20261215_01/workbench_jsdom.log) 验证三种配置、五个研究页签、回执标识、声明与修复、恶意文本按纯文本展示、项目导入、两次表单求解、方案比较、预览和对话续算。浏览器控制不可用，真实浏览器布局及交互仍待复核。

**冻结场景对照**　[离线报告](../results/research/agent_v5/f53_20261215_01/offline/report.md)和[模拟 HTTP 报告](../results/research/agent_v5/f53_20261215_01/mock/report.md)分别附有 `runs.jsonl`、`comparison_summary.json`、`comparison_summary.csv`。每组为开发集 15 题和留出集 15 题，共 53 轮。逐项核对输入摘要、120 条整题记录与 212 个轮次。每组 15 轮开放回答均标为 `pending_human_review`。若客观检查已失败，整题计失败并保留该轮人工评审要求。

| 运行方式 | 版本 | 通过 / 失败 / 待评 | 通过率 | 无关工具 | 漏调 | 参数正确 | 模拟请求 | P50 / P95 毫秒 |
|---|---|---|---:|---:|---:|---:|---:|---:|
| 离线 | V4 | 16 / 11 / 3 | 53.33% | 0/14 | 3/38 | 23/23 | 0 | 10.52 / 115.58 |
| 离线 | V5 | 19 / 2 / 9 | 63.33% | 0/14 | 1/38 | 23/23 | 0 | 12.65 / 134.46 |
| 模拟 HTTP | V4 | 16 / 10 / 4 | 53.33% | 1/14 | 1/38 | 23/23 | 126 | 19.36 / 173.77 |
| 模拟 HTTP | V5 | 18 / 2 / 10 | 60.00% | 0/14 | 0/38 | 23/23 | 90 | 15.77 / 142.10 |

V5 模拟传输中 36 轮发起成稿，21 轮直接采纳，15 轮修复后采纳，其中 12 轮确定性修复、3 轮模型修复。50 轮发起模拟请求，1 轮完整回退。模拟响应未提供 token 用量，记录为空。离线和模拟结果均不能推断真实在线质量或耗时。

**未通过场景**　两组 V5 均在 H15 引用了无关条文。离线 H14 的“排头那一处”追问再次查询预测，未取得首位单元的工程事实。模拟 H03 的草稿遗漏分布外风险提示，程序补齐后通过最终核验，仍未满足冻结的原稿无拒绝要求。未按留出题改写路由或评分条件。D01 三轮客观检查均通过，配置追问的开放评分仍待人工复核。

**追踪与额度**　并发测试使用 LangSmith 替身，核对根记录、阶段、并行工具、模型子记录及创建和结束载荷，`privacy_issues` 未发现违规。启动、提交或回写失败未影响业务结果。超时保留本地答复，HTTP 额度耗尽返回 429，含成稿和修复阶段中断。用本地替身验证双版本共用 3 次探针额度，预留序号连续，禁止重用旧批次。真实 DeepSeek 和远程 LangSmith 调用均为 0。在线探针须显式选择 `--mode live-probe --allow-live --out <独立批次目录>`，两版共用批次根目录的 `live_probe_ledger.sqlite3`。默认上限 25 次，最大 50 次。`--trace-langsmith --tags <脱敏标签>` 仅用于在线批次。未启动真实探针或远端复核。

**回归与完整性**　指定 V5 套件通过 117/117，耗时 28.33 秒，其中本步新增 23 项。V4、V5 和 Phase E 联合回归共 298 项，296 项通过，2 项失败，耗时 147.10 秒。`test_diagnostic_and_current_agent_adapters_are_both_sealed` 和 `test_seal_chain_and_phase_e_manifest` 均在主线目录清单检查处失败。`--verify-only` 启动前报告 21 个未登记 V5 文件，结束时共 29 个，差集恰为本步新增的 8 个文件。独立计算已登记的 171 个主线文件摘要，全部相符，其中含 28 个 V4 Python 源文件。另与启动前比对 V4 数据库目录 69 个文件、V4 源目录 55 个文件（含既有缓存）和 V4 应用、配置、脚本、测试、README、环境文件，合计 154 个文件的路径和 SHA-256 均不变。未改清单和信任锚，未提交或推送。后续由主责方逐项复核并登记，再做发布核验。

**复现命令**　仓库根目录执行。下列评测使用本轮批次路径，重跑时请换用新目录以保留原始记录。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
.venv/bin/python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode offline --split all --agents v4,v5 --out results/research/agent_v5/f53_20261215_01
.venv/bin/python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode mock --split all --agents v4,v5 --out results/research/agent_v5/f53_20261215_01
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v5 -v
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v4 tests/agent_v5 tests/thesis_evaluation_v3 -v
.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only

# 沿用以上环境变量，以独立临时状态体验 CLI 和工作台
trial_dir=$(mktemp -d /private/tmp/roadkg-v5.XXXXXXXX)
.venv/bin/python -B scripts/agent_v5/cli_chat.py --mode offline --db-dir "$trial_dir" --session trial --prompt "你是什么模型？"
.venv/bin/python -B scripts/agent_v5/run_agent_v5_server.py --port 8782 --db-dir "$trial_dir" --mode offline --no-trace

# 仅在需要恢复已停止的 V4 时使用。此入口默认启用在线模型
.venv/bin/python -B scripts/agent_v4/run_agent_v4_server.py --port 8781
```

<a id="agent-v5-release-20261215"></a>
## 2026-12-15 Agent V5 终验、审阅修复与主线封存

完成 [实施计划](agent_v5_orchestration_plan.md) 全部阶段与真实在线/浏览器闭环验收，见 [Agent V5 最终验收报告](../results/research/agent_v5/eval_final/agent_v5_acceptance_report.md)。

**在线探针与 LangSmith 调优**　严守仅用开发集（`D01,D06,D08,D13,D14,D15`，共 13 轮）调优规则：R1 消耗 `16/25` 次 `deepseek-v4-pro` 请求（P50 `41.23 s`、P95 `166.75 s`，0 通过 / 3 失败 / 3 待评），暴露二次规划参数错位、预测默认参数不一致与核验绑定问题；中断 R2（占用 `7/20` 笔，含 1 笔未结算预留）定位版本回滚缺陷；修复后 R2b 在 `17` 次上限内完成全 6 题（消耗 `14` 次，三批合计 `37/50`），D01 第 3 轮发布 `plan_v2`，D08、D15 通过，P50 降至 `17.18 s`（-58.3%），P95 降至 `75.97 s`（-54.4%），12 对可比轮次总 token 降 `40.1%`。远程 LangSmith `roadkg-local` 回读 `30 roots / 233 runs`，`privacy {'ok': True, 'issues': {}}`。[两轮真实探针对照](../results/research/agent_v5/live_probe_r2b/round1_vs_round2.md)。

**独立代码审阅与真实 Chrome 验收修复**　针对 `codex_review`（`review-astra` / `ultra`，`cx_mxoh0kz2_44c3f3`）指出的全部 `10 P1 + 9 P2` 缺陷逐项重构并新增 66 个回归用例；随后在真实 Google Chrome（临时端口 `8789`，`offline` 模式）验收中，验证五研究页签与声明/证据抽屉并捕获 `_portfolio_command` 封闭词表误拒内置“500 万元连片试排”的缺陷。改用结构化子句肯定/否定/疑问判定后复测，Chrome 零控制台错误、零失败请求完成“身份问答 → 广云 500 万元 `plan_v1` → 降预算 400 万元 `plan_v2` → 新会话快捷试排 `plan_v3`”全流程。注：`live_probe_r2b` 运行在审阅修复与浏览器修复前，后续未再追加在线付费请求。

**最终对照评测（`eval_final`）与主线封存**　30 场景 53 轮回放中，V5 在 Offline 与 Mock HTTP 均达成 **19 通过 / 0 失败 / 11 待人工复核**（对比 V4 Offline 16/11/3、Mock 16/10/4）：Dev `8/0/7`、Holdout `11/0/4`，`missed_tools` 与 `unnecessary_tools` 均为 `0.00%`，`multi_turn_state` 为 `11/11`（100%），Mock 模型请求从 `126` 次降至 `77` 次、同轮额外规划从 `36` 次降至 `1` 次、完整回退率从 `15.22%` 降至 `2.04%`、`verifier_probe_accuracy` `6/6`、`mock_draft_accuracy` `3/3`。已将 30 个受控 V5 文件登记入 [主线清单](../configs/thesis_evaluation_v3/mainline_sha256.json)（活跃文件 201 项），更新 [manifests.py](../src/pavement_knowledge/core/manifests.py) 的 `LOCK_SHA256 = 8535a5caf4ccfc7e8e966baee7ca9ed37a698d91ed4f731e653a76e2ed565f58`（变更前基线留存于 [archive/pre_agent_v5_20261215/](../archive/pre_agent_v5_20261215/)）。

**联合回归与待办**　Phase E `--verify-only` 通过（`drift=[]`，`sha256=a67e4c96...`，170 诊断 + 201 主线 + 830 F0 项全匹配）；`tests/agent_v4`（147）+ `tests/agent_v5`（201）+ `tests/thesis_evaluation_v3`（34）联合回归 **382/382 通过**（耗时 `184.45 s`）。待办：11 题（15 轮）开放性回答待人工专家盲评，审阅补丁后如需在线复核可另建独立探针批次目录。

```sh
# 验证主线完整性与联合回归
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v4 tests/agent_v5 tests/thesis_evaluation_v3 -v

# 启动 Agent V5 工作台（默认端口 8782，独立于 8781 V4）
.venv/bin/python -B scripts/agent_v5/run_agent_v5_server.py --port 8782 --mode offline

# 回退 / 启动原 Agent V4 入口（默认端口 8781）
.venv/bin/python -B scripts/agent_v4/run_agent_v4_server.py --port 8781
```

<a id="agent-v5-1-20261216"></a>
## 2026-12-16 Agent V5.1 能力问答与直答追踪

**复现与修复**　工作台的两次模型请求均成功，最终答复都来自本地配置说明。旧版只要看到 `capabilities` 路由，就会丢弃模型直答。历史追踪没有保留模型原文，无法反推当时的草稿。用模拟传输注入切题的直答后复现了覆盖行为，最初的 8 个专项用例全部失败。

[能力问答](../src/pavement_knowledge/agent_v5/capabilities_v5.py) 将模型身份、运行模式、业务能力、项目工具和使用方法拆成可组合的主题。原答先独立核验，再按需附上本地资料。工具顺序和可见范围沿用模型请求的注册表与项目过滤逻辑，连续追问按上次展示的工具标识关联，并重新核对当前范围。仅询问用途时不执行计算。空项目可检索规范、讨论方法、整理说明，开展路段分析前需导入资料或切换项目。方案、预算与查询上下文保持独立。已有会话缺少新字段时按默认值读取。

**工作台与 LangSmith**　在“证据与声明”中查看模型提议、最终路由、直答处理方式及原因。根追踪按枚举记录 `proposed_route`、`route_kind`、`direct_answer_outcome`、`direct_answer_reason`、`capability_topics` 和 `local_fact_topics`。新增字段不含问题、答复、工具参数、工程资料或会话原始标识。用模拟追踪客户端验证白名单及拒绝未登记值。没有发送真实模型请求或上报本轮测试对话，线上语义质量及新增字段的远程回读尚未验证。

**回放**　[离线](../results/research/agent_v5/v5_1_20261216_02/offline/report.md) 与[模拟 HTTP](../results/research/agent_v5/v5_1_20261216_02/mock/report.md) 各 30 个冻结场景、53 轮，均为 19 个通过、0 个失败、11 个待人工复核（15 轮）。无关工具调用 0/14、漏调 0/38、参数正确 23/23、多轮状态保持 11/11。第一批模拟逐字核对发现报告导出后来源仍显示模型原稿，已按实际导出结果修正。第二批 77 次模拟请求中有 10 次首轮模型直答，5 次原样保留、2 次补充本地资料、3 次由方案快照、歧义澄清或导出结果替换。无记录原因的替换为 0/10。本地资料覆盖 4/4 个已识别的能力子问题。这些数字仅描述程序行为，开放问答的相关性和替换的必要性仍需独立评估。

**专项验证**　[新增测试](../tests/agent_v5/test_capability_answers_v5_1.py) 23 项通过。独立 Chrome 工作台在临时目录和 8789 端口使用模拟模型、真实本地工具与关闭远程追踪的服务，跑通 7 轮会话。Standard 的身份与业务能力问答切换到 Pro 的[工具清单](../results/research/agent_v5/v5_1_20261216_02/ui_catalog.png)与[序号追问](../results/research/agent_v5/v5_1_20261216_02/ui_followup.png)，再切换 Offline 复核清单并按 500 万元试排。插入工具咨询后降到 400 万元，保留广云范围和禁用工法，刷新后仍为 `plan_v2`。无脚本异常或业务接口失败，浏览器自动请求的 `/favicon.ico` 返回 404。

**主线登记**　[变更前快照](../archive/pre_agent_v5_1_20261216/) 保存 V5 的清单和信任锚。仅更新逐项核对的 10 个 V5 文件并新增 2 项，当前主线 203 项，`LOCK_SHA256 = fb4c29c2776c3619c35cab042fff0a00787bef28ffc5623d4e85f9ead37ed605`。Phase E 核验 376 项、独立诊断 170 项、F0 九份清单 830 项及未暴露题集 74 项，`drift=[]`。历史发布、冻结题库及 V4 实现保持原样。

**复现**　下列命令在仓库根目录执行。再次回放时使用新的批次目录。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v5/test_capability_answers_v5_1.py -v
.venv/bin/python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode offline --split all --agents v5 --out results/research/agent_v5/v5_1_20261216_02
.venv/bin/python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode mock --split all --agents v5 --out results/research/agent_v5/v5_1_20261216_02
.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v4 tests/agent_v5 tests/thesis_evaluation_v3 -v
```

**联合回归与启动**　V4、V5 和 Phase E 共 405 项通过，耗时 192.61 秒。旧进程停止后，使用根环境执行 `.venv/bin/python -B scripts/agent_v5/run_agent_v5_server.py --port 8782`，沿用本地模型和 LangSmith 配置。健康接口返回 `ok`，默认 `pro`、`deepseek-v4-pro`，配置可用。已核对服务返回的 HTML、JavaScript 和 CSS 与本轮登记文件逐字节一致。检查过程没有向日常会话发消息。

<a id="agent-v5-2-20261216"></a>
## 2026-12-16 Agent V5.2 工具参数追问与多步规划

**现场复现**　从 LangSmith 回读工作台最近 14 条追踪，共 87 个运行记录。与本机 V5.1 的会话和调用用量核对后，最近 7 轮中有 5 轮为 `local_fallback`，均记录 `unbound_quantity`，修订次数均为 0。截图中 Pro 对 `search_domain_knowledge` 参数的回答耗时 13.11 秒。模型请求成功，原答被判定缺少数字依据，最终只显示工具用途。旧版没有为参数默认值绑定接口定义，也没有记住刚介绍过的单个工具。日志未存当时被拒的正文，无法指认具体触发数字。

**处理方式**　[工具问答](../src/pavement_knowledge/agent_v5/capabilities_v5.py) 按当前项目可用范围、上一轮展示顺序和单个工具指代解析提问。参数名称、类型、必填性及默认值来自执行时使用的公开 Schema。模型解释参数如何选用，系统补充接口事实。默认值须对应具体字段，不能借相同数值通过工程事实核验。工具用法及参数解释中的无依据数字可触发一次 `repair_direct`，只传脱敏短问句、拒绝类别和公开工具说明，修订失败仍能查看接口。多主题答复中已有完整清单时保留原顺序，避免重复追加。

[模型决策](../src/pavement_knowledge/agent_v5/llm_client_v5.py) 可提出有序步骤及每步理由。步骤不携带可执行参数。明确只给计划时，即使误提议计算也不调用工具。[编排器](../src/pavement_knowledge/agent_v5/orchestrator_v5.py) 分别核对说明和步骤，单处问题保留其余步骤及顺序并标记 `model_partial`。新排序任务不再直接走旧榜首追问。实际执行时，排序与依赖首位单元的事实查询分批运行，单元编号由本轮回执绑定。支持模型通过 `needs_followup` 说明两步依赖，独立动作仍可并行。工作台显示实际执行顺序，LangSmith 只增加规划步数、修订调用和枚举结果，不传计划正文、候选草稿或工具参数。

**有限在线验证**　授权上限为 8 次，临时会话及合成项目使用独立探针账本。第一批 5 次，第二批只读核对已用量后上限设为 3 次。合计 Standard 3 次、Pro 5 次，均成功返回，共 33,706 token。未占用交互和正式评测账本。下表分阶段记录开发中的实际观察，不能当作最终版的总体回退率。

| 问题与阶段 | 请求次数 | 用时 | 观察结果 |
|---|---:|---:|---|
| Standard 工具清单 | 2 | 3.47 秒 | 模型修订后给出完整分类，重复追加目录的问题随后修正 |
| Standard 详细介绍第一个工具 | 1 | 1.83 秒 | 正确定位到检索工具。模型误称字符不足会逐条截断，随后按实现补充整条跳过和初选数量的说明 |
| Pro 截图原问题 | 2 | 31.25 秒 | 经一次模型修订，保留使用建议并显示三个参数、类型、约束及默认值。未执行检索 |
| Pro 只规划，首次 | 0 | 低于 0.01 秒 | 被本地旧榜首澄清提前截走，随后修正分流 |
| Pro 只规划，重试 | 1 | 59.19 秒 | 生成两步、执行零次。整段核验报 `unbound_quantity` 和 `unsupported_capability`，当时仍全段回退。随后改为逐项核对 |
| Pro 明确要求先排优先级再查首位依据 | 2 | 92.96 秒 | 模型一次提议两项工具，分两批执行。合成项目 `basin_short` 排首位的 BS07 与第二份回执的目标一致。两份回执通过核验，模型原答保留 |

两批本地记录分别在 [首次](../results/research/agent_v5/v5_2_20261216_01/live/turns.jsonl) 和 [后续](../results/research/agent_v5/v5_2_20261216_01/live_after/turns.jsonl)。LangSmith 两批共 6 条追踪、43 个运行记录，逐轮核对请求、工具批次、修订和答复来源，隐私检查均通过。`verified` 只指存在且通过核验的工程回执。授权额度已用完，最后的逐项保留、检索语义提示及简短确认执行只做了模拟和离线验证。真实模型仍可能出错，在线等待时间较长，合成路网不能证明真实工程准确性。

**本地验证**　[新增 17 项测试](../tests/agent_v5/test_tool_dialogue_v5_2.py) 和 V5.1 的 23 项全部通过。涵盖已登记的所有工具、跨轮及重启追问、数字与字段错配、调用范围、修订上限、只给计划、局部保留、新旧首位及确认执行。[离线](../results/research/agent_v5/v5_2_20261216_01/offline/report.md) 和[模拟 HTTP](../results/research/agent_v5/v5_2_20261216_01/mock/report.md) 各回放 30 个冻结场景 53 轮，每组 19 通过、0 失败、11 待人工复核。无关调用 0/14、漏调 0/38、参数正确 23/23、多轮状态保持 11/11。模拟请求中唯一整段回退是 H12 注入未授权派工动作，未执行。人工评审仍需独立完成。

临时 8789 工作台使用模拟 HTTP、合成项目和真实本地工具，关闭追踪。独立 Chrome 跑通 6 轮，包括 [参数追问](../results/research/agent_v5/v5_2_20261216_01/ui_parameters.png)、[只给步骤](../results/research/agent_v5/v5_2_20261216_01/ui_plan.png)、[确认执行](../results/research/agent_v5/v5_2_20261216_01/ui_execution.png) 和[局部保留](../results/research/agent_v5/v5_2_20261216_01/ui_partial.png)。刷新后仍能看到六轮对话与执行顺序。无脚本或业务接口错误，浏览器自动请求的站点图标返回 404。批次输出和临时账本仅在本机保存。

**版本核验**　原清单和信任锚见[变更前快照](../archive/pre_agent_v5_2_20261216/)。只登记 8 项 V5 文件变更与 1 个新测试文件。主线 204 项，`LOCK_SHA256 = 1d4821a018a15cff1499dfda73e68d7f9c7dd1fd822d5752edfd8ce77ca9cb77`。Phase E 376 项、独立诊断 170 项、F0 九份清单 830 项及未暴露题集 74 项，`drift=[]`。变更前后核验输出仅活跃文件数增加 1。

**实际命令**　复跑本地评测时请另选新目录。以下两条 LangSmith 查询只读，未包含任何发起付费请求的命令。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
node --check app/agent_v5/app.js
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v5/test_tool_dialogue_v5_2.py tests/agent_v5/test_capability_answers_v5_1.py
.venv/bin/python -B scripts/agent_v5/inspect_langsmith_traces.py --tags agent-v5 live-probe round-521216 --limit 8 --json --check-privacy
.venv/bin/python -B scripts/agent_v5/inspect_langsmith_traces.py --tags agent-v5 live-probe round-521216b --limit 8 --json --check-privacy
.venv/bin/python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode offline --split all --agents v5 --out results/research/agent_v5/v5_2_20261216_01
.venv/bin/python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode mock --split all --agents v5 --out results/research/agent_v5/v5_2_20261216_01
.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v4 tests/agent_v5 tests/thesis_evaluation_v3 -v
```

**联合回归与上线**　V4、V5 和 Phase E 共 422 项通过，用时 188.19 秒。清单登记后，旧进程仍使用旧信任锚，健康检查短暂返回 500。确认无在途调用后，用 SIGINT 正常结束原工作台，执行 `.venv/bin/python -B scripts/agent_v5/run_agent_v5_server.py --port 8782`。健康接口恢复 `ok`，默认 Pro，配置可用。已逐字节核对首页、脚本和样式，读取旧会话并刷新原浏览器页面，历史回答与已保存的方案保持原样。交互账本切换前后均为 16 次，未在日常会话重发问题。

<a id="agent-v5-standalone-20261216"></a>
## 2026-12-16 · Phase F · Agent V5.2 独立运行与资料缺项处理

**迁移范围**　迁移前版本为 `681140d`。原 V5.2 通过导入旧 Agent 并动态替换函数依赖来调用工程工具。本次将项目导入、11 个工程工具、会话约束、证据与金额核验、交付、工作台和评测所需代码提取到 [V5 源码](../src/pavement_knowledge/agent_v5/)、[脚本](../scripts/agent_v5/) 和 [工作台](../app/agent_v5/)。移除旧包、服务、CLI、页面、配置、专属测试、双版本评测入口及旧 PCI 接入脚本。保留 V5.2 的编排器、检查点格式、模型客户端和工作区边界。现行地址为 `/agent_v5/` 和 `/api/v5`，默认端口 8782。项目指令旧版阶段表中 F 的包名和 8781 端口记录早于这次迁移。

**版本核查**　204 份原活跃文件中移出 51 份，新增 31 份，修改 32 份，现为 184 份。保留全部 123 项既有受控资产，另登记 20 份迁移前原件及其 [SHA256SUMS](../archive/pre_agent_v5_standalone_20261216/SHA256SUMS)。源码快照使用不可导入的 `.snapshot` 后缀，仅用于复核发布版本。完整旧版可从 Git 历史追溯。当前清单 SHA-256 为 `9108abb74861bad5f0e31f82adfaa599f486605d1bf973e62814954e42be4785`。冻结预测模型仍从 `databases/agent_v4/models/forecast_bundle_2024.pkl` 只读加载，未移动旧库、账本和盲评包。外部模型标识 `deepseek-v4-pro` 保持不变。

### 定向反例和处理结果

| 检查 | 实测结果 |
|---|---|
| 单元缺项与局部计价 | 合成 8 单元完整时有 56 项工法计价。缺 1 个单元的面积或结构类别后，仍有 8 个排序、7 个可计价单元、49 项计价，单查 BS00 仍有 7 项。缺末单元面积、预算 42 万元时选出 2 段，支出 258,125 元，求解间隙和独立复算误差均为零。中间缺项时禁止跨缺口连片。 |
| 空间分块 | 1 个历史桩号缺失时保留其余观测的真实空间块。定位不全的路线中，无法定位的历史行不进入空间校准折。合成数据仍为 7+1 两块，8 条预测均使用空间校准。 |
| 规范检索 | 日常养护、灌缝及预防性养护可以命中已审核并逐字核实的条文，通用检索短语、无关主题、版本或范围冲突不作为依据。 |
| 独立工具 | 按所选范围分别检查排序、计价和组包条件。单项资料不足保留其他获授权查询，越权、跨项目和非法参数仍在执行前拒绝。缺输入、约束不可行、求解器未认证分别记录。 |
| 补检与工单 | 默认路网 14,090 个单元中 314 个需五指标补检，其中低 PCI 队列 268 个，修复复核队列 46 个。按实际观测核对，各有 314 个单元缺 RQI、RDI、PBI、SRI。L1 按指标和单元列出，费用待核。L2 工单单独计算，显示条数不改变补检范围。 |
| 试排与解释 | “请试排方案并解释依据”与分句表达均能执行。拒绝、询问是否执行和只问含义均不产生新方案。 |
| 数字直答 | 模拟模型提出“分 2 步”可以保留，无回执支出金额仍被拒绝。可独立核验的段落单独保留。 |
| 年份和情景比较 | 支持多个年份与交通增长情景的组合，按相同单元集合等权汇总，逐项校对预测原表和声明路径。处治年份与预测目标年分开。 |
| 专业写法 | `PCI/RQI/SRI`、`元/平方米` 和 `65元/㎡` 可以得到专业解释。本地路径、凭据和原始表格仍受保护。 |
| 导入异常 | 无效可选指标设为缺失，缺 PCI 的观测隔离。逐行保留来源、原值和处理动作到项目内 `import_issues.jsonl`。不把无效安全标记当作核查通过。主键冲突、未来交通及悄然回退至旧年份仍被拦截。 |
| SMAA 权重 | 固定、部分固定及仅有一个可行点的区间均可计算，空可行域仍报错。 |
| 零补测预算 | 显式 0 元保留为零，未获资金的必测项仍保留。省略参数才采用默认预算。 |

共享计算仅改动 [A 的养护分流](../src/pavement_knowledge/knowledge_v4_1/network_adapter.py)、[B 的空间分块](../src/pavement_knowledge/prediction_v3_1/panel_adapter.py) 和 [C 的权重抽样](../src/pavement_knowledge/decision_v3/smaa_full_archive.py)。旧版实验数据、正式报告和冻结清单均未改写。合成路网用于检查程序行为，不能证明外部路网精度。

### 回归和复现

- 七目录联合回归 626 项通过，用时 184.37 秒。独立 PCI 离线验收 8/8，通过接口对照自然轨迹、处治证据、历史缺失与冲突、单指标回退和外部项目隔离。
- 在迁移前版本创建合成项目和两轮 V5.2 会话，迁移后复制到临时目录，恢复 `plan_v1`，将预算改为 40 万元并得到 `plan_v2`，2 段、支出 302,000 元。运行时未加载旧 Agent 模块。另以离线模式在本机随机端口启动工作台，检查健康接口、4 个静态资源、3 轮对话及旧入口 404，验证完正常关闭。未重启日常服务。
- [离线回放](../results/research/agent_v5/standalone_20261216/offline/report.md)和[模拟 HTTP 回放](../results/research/agent_v5/standalone_20261216/mock/report.md)各 30 个场景、53 轮。每组 19 通过、0 失败、11 待人工复核（15 轮），参数 23/23，独立核验探针 6/6，模拟实际成稿探针 3/3。批次结果仅保存在本机。真实外部模型调用为 0，未启用远程追踪。开放问答仍需独立评分，本轮结果不用于推断在线模型质量。
- Phase E `--verify-only` 复核主线 184 项、独立诊断 170 项、原 Agent 交付 28 项、客户端 751 项和 E 的 376 项，9 份 F0 清单合计 830 项，未暴露项 74 项，均无漂移。未重训、重建历史发布或启动后续研究阶段。

下列命令在根目录执行，使用既有统一环境。复跑评测时需更换为新的批次目录，PCI 验收写入独立临时目录。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
node --check app/agent_v5/app.js
(cd archive/pre_agent_v5_standalone_20261216 && shasum -a 256 -c SHA256SUMS)
uv run --no-sync --frozen --offline --no-env-file python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning -q tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v5 -o addopts='' -ra
uv run --no-sync --frozen --offline --no-env-file python -B scripts/prediction_v3_2/run_v5_acceptance.py --out "$(mktemp -d /private/tmp/roadkg-pci-v5.XXXXXX)"
uv run --no-sync --frozen --offline --no-env-file python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode offline --split all --agents v5 --out results/research/agent_v5/standalone_20261216
uv run --no-sync --frozen --offline --no-env-file python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode mock --split all --agents v5 --out results/research/agent_v5/standalone_20261216
uv run --no-sync --frozen --offline --no-env-file python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-v5-import-20261216"></a>
## 2026-12-16 · Phase F · 地区数据中文匹配

在 [V5.2 工作台](http://127.0.0.1:8782/agent_v5/) 选择「导入地区数据」和「预览字段匹配」。同一份 Excel 可切换工作表。切换后重新读取该表的表头、样例、缺失数和年度，每次确认创建一个独立项目。CSV 和 Parquet 仍可用。预览不创建项目。

- 在「中文标准字段」列点开任一单元格，可搜索中文名称、别名或缩写。统计栏可筛选已匹配、仅查阅和已跳过的列。重复选用同一字段会同时标出冲突列，改配或跳过其中一列即可。
- 年份列或分年指标优先。两者都缺时，工作表名中唯一的四位年份会预填到「检测年份」，可手动修改。表名有多个年份时需自行填写。起终点和路段长度可逐列选择米或千米，桩号也支持 K+米。无单位时会根据起终差与路段长度建议单位，确认前仍需核对。
- 没有单元编号时，按路线、方向、起终点和已有车道生成稳定编号。车道未知时保留为空，同一路段同年冲突仍需区分。路段级数据可做工程查询和初筛，缺车道的单元不进入车道级排序或计价。
- 标准 PCI、修补折减值、分级字段分别处理。检测指标中的横线保留原值和来源，按缺测统计，实测零值仍参与计算。原表分级、收费属性、修补和病害数量等标为「仅查阅」，可在「研究工作台 → 单元详情 → 导入字段与原表资料」查看。修补痕迹不作为已施工记录。
- [中文字段字典](../src/pavement_knowledge/agent_v5/import_fields.py)、[导入逻辑](../src/pavement_knowledge/agent_v5/data_onboarding.py) 与 [浏览器界面](../app/agent_v5/app.js) 共用稳定字段编号。切表使用同一暂存令牌。确认时按所选工作表重新读取并保留源文件名、工作表、行号和单位选择。

### 验证范围

七个测试目录联合回归 **638 项通过**，耗时 192.38 秒，其中包括新增的 12 项[地区表导入](../tests/agent_v5/test_regional_import.py)和[前端匹配状态测试](../tests/agent_v5/test_tracing_server_cli_v5.py)。

在本地隔离目录对工作簿的 5 张年度表逐张预览、导入和回读，核对单元数、年份、技术等级、路面类别和米制长度。首表的列均已匹配或保留为仅查阅，部分早期工作表仍有跳过的列。可在确认前筛选「已跳过」逐列核对。首表经 Chrome 完成中文查找、键盘选取、跳过与改配、冲突提示、切表、确认、路线选择器与单元详情检查，桌面和 390 像素窄屏无横向溢出。原始工作簿导入前后 SHA-256 相同，未将原表、截图、私有项目和账本加入版本库。验证未向外部模型发送请求。

[更新前的主线清单与核验代码](../archive/pre_agent_v5_import_20261216/SHA256SUMS) 保留在独立目录。既有 144 项受控资产的摘要保持原值。新主线 186 项，登记清单 SHA-256 为 `44dbaee130f9a445e7067afdfcd616cb25cfabe82f1dd722232090ae551aa65f`。Phase E 核验 376 项、9 份 F0 清单 830 项、未暴露项 74 项，均无漂移。登记切换时旧进程因内存中的清单摘要过期而暂时返回 500。按用户确认正常停止旧进程，以当前 macOS 登录会话独立启动 8782 的 live / Pro 服务，复测健康状态、项目数、4 个静态文件及切表接口通过。未变更模型配置，无需启动下一个研究阶段。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
node --check app/agent_v5/app.js
(cd archive/pre_agent_v5_import_20261216 && shasum -a 256 -c SHA256SUMS)
uv run --locked --no-sync python -B -m pytest -p no:cacheprovider --basetemp="$(mktemp -d /private/tmp/roadkg-import.XXXXXX)/full" --tb=short -W error::FutureWarning -q tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v5 -o addopts='' -ra
uv run --locked --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-v5-regional-20261216"></a>
## 2026-12-16 · Phase F · 多年度项目、路况分析与地区资料

### 工作台操作

1. 在 [V5.2 工作台](http://127.0.0.1:8782/agent_v5/) 选「导入地区数据 → 预览字段匹配 → 全选年度表」。也可以只勾选部分工作表。逐表检查中文字段、检测年份、标准 PCI 列、桩号和长度单位。预览保留各表的修改，确认后统一校验并创建一个独立项目。原单年项目继续可用。
2. 在「地区资料与分析」中选择年份、政区、路线或方向，查看实测统计、分级、低分位置和五年 PCI 预测。点击单元可回看对应年份的原表字段。年度数据的覆盖范围随检测计划变化，图中实测点按年独立显示。
3. 通过「添加地区资料」导入 PDF、DOCX、TXT、Markdown、图片或粘贴文字。选择气候与冻融、交通与荷载、历年养护、巡查与病害、地方规范、规划与资金等类别，填写适用范围、成文年份和实际可用年份。可检索、停用或恢复资料。macOS 使用 PDFKit 和 Vision 在本机读取 PDF 与图片中的文字，照片病害需人工描述和复核。
4. 可以直接问“评价当前项目最近一年的路况怎么样”或“预测全项目未来五年 PCI 衰退趋势”。选中范围后也可单独查实测、次年模型和多年情景。旧会话保留原答，更新后重新提问即可获得新结果。

### 计算与证据

- [导入](../src/pavement_knowledge/agent_v5/data_onboarding.py)逐表处理字段和单位，保留工作簿摘要、工作表、行号、字段映射和缺测标记。单位不明的病害数量作为原表参考。优先用稳定单元编号，缺编号时根据路线、方向、已有车道和起终桩号构建标识。跨表检查同年重复、跨路线冲突和空间矛盾。保留历年记录与最新年单元，分别列出历年覆盖、实际连续年配对和最新单元的历史长度。
- [路况评价](../src/pavement_knowledge/agent_v5/regional_assessment.py)对所选范围的全部有效记录逐指标等权统计。分级比例使用原表中分级已知的单元作分母。此前明确的路况问题可能被规划为澄清，导致没有工具回执，草稿中的数字无法核验。现由 [Agent](../src/pavement_knowledge/agent_v5/orchestrator_v5.py) 直接调用本地统计或预测工具并核验回执，Pro 下也无需外部模型。修正了带空格的年份和年限被误判为表格行的问题。原始数据行仍拦截并提示使用导入入口。
- [五年规划预测](../src/pavement_knowledge/agent_v5/regional_forecast.py)沿用起报年单元，仅使用本项目截至起报年可取得的检测记录。按相邻年同单元配对，排除已知路面类型变化，保留失访分母，调用现有 Markov 与逆删失概率加权方法估计无新增养护情景。缺少实测重车序列时只展示基准情景。显示项目配对数、选中范围配对数、历史覆盖和缺少训练配对的路线数。不同删失处理产生敏感性范围，不能解释为置信区间。次年模型单独计算，缺少多年配对时保留实测和可用的次年结果。
- [地区资料](../src/pavement_knowledge/agent_v5/regional_materials.py)按项目隔离，保留原件、摘要和段落、页码、表行等位置。按范围、时间、类别和关键词匹配原文，将有关指标和低分单元列为核查线索。历史回看排除未来资料和实际可用年份未知的资料。最新检测年可勾选“复核时纳入检测后至今新增的资料”。资料不会自动改变实测、预测参数、规范效力或预算，正文不传入模型提示。

### 验证与保留事项

- 只读样表在隔离项目完成五张年度表合并，逐表核对字段、行数、桩号、单元标识、指标和来源，原文件 SHA-256 不变。检查历史截断、配对范围、次年与多年预测、单年项目和已导入项目兼容性。Chrome 验证中文匹配、合并、路况直答、预测图、原表回看和资料关联，桌面与 390 像素窄屏未见横向溢出。另以合成资料检查普通与扫描 PDF、图片识别、DOCX 表格、文本、检索、停用恢复及跨项目隔离。
- 七个目录联合回归 **651 项通过**，耗时 181.91 秒。[地区工作流测试](../tests/agent_v5/test_regional_workflow.py)涵盖原提问、模型额度耗尽、空格变体、隐私过滤和外部提示隔离。另以禁止外部请求的模拟 Pro 客户端验证样表项目的 5 个实测及预测问题，均直接获得通过核验的本地回执。
- 离线及模拟回放各 30 题 53 轮，均为 19 题通过、0 题失败、11 题待人工复核，实际外部模型请求 0 次。本地最终批次位于 `results/research/agent_v5/regional_20261216/replay_final/`。以上结果验证数据处理和编排，地区预测精度仍需后续独立观测检验，历史养护记录的完整性仍需核实。
- [升级前清单及核验代码](../archive/pre_agent_v5_regional_20261216/SHA256SUMS)另存快照。原 147 项受控资产摘要保持不变，现有主线 191 项，受控资产 150 项。主线清单 SHA-256 为 `2e5010f099488410fb3462b1734347dd667f1b2f0b16739bf55fde1908b6bf44`。独立副本预检和正式 Phase E 核验一致，E 的 376 项、9 份 F0 清单 830 项、未暴露 74 项、独立诊断 170 项、历史 Agent 交付 28 项、客户端 751 项均无漂移。
- 按原 live / Pro 参数在无活动请求时正常切换 8782，逐项只读比对健康状态、项目和会话标识、项目文件摘要、模型配置及调用计数，检查四个静态文件、原有项目实测与资料查询。未向正式工作台导入样表或添加资料，未改动旧项目和会话。未启动新的研究阶段。

下列命令按同一环境复核。重跑时请保留原批次并指定新的评测输出目录。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
node --check app/agent_v5/app.js
(cd archive/pre_agent_v5_regional_20261216 && shasum -a 256 -c SHA256SUMS)
workdir="$(mktemp -d /private/tmp/roadkg-years.XXXXXX)"
uv run --locked --no-sync python -B -m pytest -p no:cacheprovider --basetemp="$workdir/full-final" --tb=short -W error::FutureWarning -q tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v5 -o addopts='' -ra
uv run --no-sync --frozen --offline --no-env-file python -B scripts/agent_v5/run_agent_v5_evaluation.py --split all --agents v5 --out "$workdir/replay_final" --mode offline
uv run --no-sync --frozen --offline --no-env-file python -B scripts/agent_v5/run_agent_v5_evaluation.py --split all --agents v5 --out "$workdir/replay_final" --mode mock
uv run --locked --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-v5-planning-20261216"></a>
## 2026-12-16　Phase F · 地区插值、参数与年度及五年养护项目库

**交付范围**　仅升级 Agent V5.2 的地区项目计算、对话、导入和工作台。使用方法、研究依据、公式及适用范围见[五年规划与验算](agent_v5_five_year_planning.md)。保留默认研究路网、历史回执和原会话年度试排流程，不修改研究模型、原始检测文件、盲评资料或历史发布。

- **输入与插值**　确认时逐行核查基础条件，严格建库另查最新年度可定位、可计价条件。多表先联合再判断中间一年空缺。只在同一单元和相同口径、前后两年均有原实测时线性插值。原记录、估计记录和异常值分开，旧项目可只读派生。下载列出两端值、年份、原工作表、行和可定位的列。禁止把补值作为实测路率、监督标签或回看真值。
- **模型与对话**　最低分档在地区层按训练样本估计连续损失，回升记零损失。增加截至上一年的滚动回看，列出配对数、偏差、平均绝对误差、沿用上年误差与实测回升比例。滚动回看不作外部精度证明。建库缺项与路况实测使用不同查询参数。工具不可用、证据未核实或模型失败时给出分阶段诊断，已核验的部分与失败项分开。未静默切换到本地回答。
- **项目参数**　可从其他项目复制计价宽度和工法单价，预算、目标、阈值和环境参数保持项目独立。已保存版本保有快照，参数版本变更时拒绝保存过期预览。可对照规范分界、目标与项目值，分开核查评定长度、达标长度与覆盖率。
- **计算节点**　A4 的 `preview_maintenance_library` 和工作台使用同一组预测轨迹。输出年度或五年首次需求、逐年储备、待核、施工段、资金占用、目标缺口、改善量及每万元改善。多期整数规划同时约束总额与年上限，连续施工段只计一次进场费。碳排放按论文同名工法参考情景或自填来源核算。只有用户通行节约与施工干扰数据齐全时才计算净收益。每个单元期内最多一次施工，不覆盖未核定修复工程、交通均衡、使用阶段排放或残值。

### 复核和结果

- [中间年缺失、截止年份及低分档](../tests/agent_v5/test_annual_gaps.py)与[地区工作流](../tests/agent_v5/test_regional_workflow.py)覆盖缺行、缺列、宽表、哨兵值、零值、跨材质、连续缺年及后一年变动不影响前期预测。五张年度表在临时副本完成合并、严格拒绝、补值逐项复算、需求预览、保存与 CSV 复核。未把外部样表或地区结果写入仓库。
- 本机已导入版本与当前工作簿的文件摘要不同。按路线、单元和年份逐项比对后，共有检测字段、插值明细、逐年预测及需求记录全部一致。当前导入多记录了面积换算来源。对照回看中，低分组的平均绝对误差高于沿用上年实测的误差，预测偏低，实际应用前应核查养护与检测变化。
- [规划测试](../tests/agent_v5/test_regional_library.py)独立穷举 125 种配置，核对达标、改善、费用、低碳、净收益五项目标和进场费。五年合成项目首年无资金、后四年各 18 万元上限，优先达标方案名义支出 57.30 万元，折现约 50.00 万元。初始年度零支出，后续拟安排仅计入相应施工年。
- 隔离 Chrome 覆盖桌面和 390 像素窄屏、整张中间表缺 PCI、参数复制、项目库筛选与明细、回看、两次连续提问及模拟 HTTP 429 和 500。旧版临时服务在清单切换后按预期拒绝新摘要，同步重启测试实例后复测通过。
- 联合回归在候选副本 **689 项通过**（192.96 秒），正式工作区 **689 项通过**（188.67 秒）。初次预检中保护目录软链导致路径保护用例失败，第二次副本缺少 F0 登记的一个隐藏文件。补齐原样副本后从头执行，无绕过校验或修改受控基线。独立 PCI 离线验收 8 项全部通过。
- 离线与模拟 HTTP 各 30 题、53 轮，均 19 通过、0 失败、11 待人工复核，实际外部请求 0 次。冻结题库未改。预期拦截与故障注入须核对未通过核验、明确错误、无替代调用和发布状态，未将失败回执改判为有效答案。结果仅存本地 `results/research/agent_v5/planning_20261216/replay_final/`。
- [切换前清单及核验代码](../archive/pre_agent_v5_feedback_20261216/SHA256SUMS)保留快照。主线 191 项中修改 45 项，增加 10 项，原有受控资产 150 项摘要未变，登记 3 个快照文件。现行清单 SHA-256 为 `a1095e85046395371f64af714ad0b30e271be4da6bf909ce724a3282783fc804`。候选与正式核验输出相同，现行 201 项、Phase E 376 项、F0 九份 830 项、未暴露基准 74 项及历史发布校验均无漂移。
- 本机 8782 在无活动连接时正常停止，首次重新登记未就绪，确认监听空闲后按相同 launchd 标签及原 live / Pro 配置恢复。仅用 GET 核对项目与会话、逐轮原文摘要、项目文件哈希、模型配置及调用数，重启前后一致。五个前端文件逐字节相符。已导入项目的插值、五年预测和一年回看与隔离复算一致。未代用户导入、创建会话或发起在线模型请求。

### 复现

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export MPLCONFIGDIR=/private/tmp/roadkg-mpl
workdir="$(mktemp -d /private/tmp/roadkg-planning.XXXXXX)"
node --check app/agent_v5/app.js
node --check app/agent_v5/planning_ui.js
(cd archive/pre_agent_v5_feedback_20261216 && shasum -a 256 -c SHA256SUMS)
uv run --locked --no-sync python -B -m pytest -p no:cacheprovider --tb=short -W error::FutureWarning -q -o addopts='' -ra --basetemp="$workdir/full" tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v5
uv run --no-sync --frozen --offline --no-env-file python -B scripts/prediction_v3_2/run_v5_acceptance.py --out "$workdir/pci"
uv run --no-sync --frozen --offline --no-env-file python -B scripts/agent_v5/run_agent_v5_evaluation.py --split all --agents v5 --out "$workdir/replay" --mode offline
uv run --no-sync --frozen --offline --no-env-file python -B scripts/agent_v5/run_agent_v5_evaluation.py --split all --agents v5 --out "$workdir/replay" --mode mock
uv run --locked --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-v5-projects-20261216"></a>
## 2026-12-16　Phase F · 项目命名、重复导入与回收站

**使用方法**　[导入和管理地区项目](agent_v5_five_year_planning.md#从检测表到项目库)。匹配页把名称移到顶部。自动推荐的名称随单表或合并范围调整，手动命名跨工作表保留。重名可直接选用下一个未占用的序号。已选文件、参数和字段匹配在名称冲突后保留。侧栏「管理项目」提供重命名、确认删除和恢复。内置空项目和默认路网受保护。

**数据处理**　[名称与回收站状态](../src/pavement_knowledge/agent_v5/project_management.py)独立于原始检测和会话绑定。新导入由服务端生成内部编号，旧项目在首次操作前沿用原编号显示。重命名和回收站操作以管理版本核对并原子替换项目目录下的 `management.json`，不修改原导入元数据、工程数据、预算和已保存方案。回收站保留本地文件，项目与会话在恢复前从工作台的可用列表移除，关联接口拒绝访问。恢复时可另选名称。旧接口仍能按原项目编号创建项目。

**验证结果**

- [项目管理测试](../tests/agent_v5/test_project_management.py)覆盖并发同名、名称校验、跨站拒绝、链接检查、过期修改、回收站重启恢复、原名称重用、预算与历史会话、保存的项目库及文件一致性。测试发现无车道列的单表在项目库预览时会对空计价集合按缺少的列排序。修复后可列待核需求，不安排资金。
- 两次从同一份外部五年度工作簿在临时目录独立导入。重名冲突后复用暂存凭据，缺少建库字段时严格模式仍会拦截。两份项目的映射、年表、行数、原表摘要与覆盖一致，移除其中一份不影响另一份。工作簿未改动。Chrome 桌面及 390 像素窄屏、macOS 独立 WebKit 视图均用合成数据验证。没有操作用户的 Safari 标签页。
- 隔离候选副本七目录 **694 项通过**（204.03 秒），主工作区切换后相关六个测试文件 **108 项通过**（22.08 秒）。[旧清单与核验代码](../archive/pre_agent_v5_projects_20261216/SHA256SUMS)已原样保留。主线 201 项中修改 11 项、新增 3 项。旧有 153 项受控资产摘要保持不变，新增 3 个快照文件。新清单 SHA-256 为 `a1db4b59237f46dc49017ae417f8bd878d44f5ce953bcd9951760218e878fc97`。候选与主工作区核验输出逐字节一致，主线 204 项、Phase E 376 项、F0 九份 830 项及未暴露基准 74 项无漂移。
- 8782 在无活动连接时按原 live / Pro 配置正常重启，约 3.8 秒就绪。只读比较重启前后项目、暂存及项目文件、会话与消息摘要、模型配置和调用数，一致。六个前端文件与工作区内容一致。未代用户导入、改名或删除任何正式项目，未调用外部模型。

### 复现

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
workdir="$(mktemp -d /private/tmp/roadkg-projects.XXXXXX)"
node --check app/agent_v5/app.js
node --check app/agent_v5/project_ui.js
node --check app/agent_v5/planning_ui.js
(cd archive/pre_agent_v5_projects_20261216 && shasum -a 256 -c SHA256SUMS)
uv run --no-sync --frozen --offline --no-env-file python -B -m pytest -p no:cacheprovider --tb=short -W error::FutureWarning -q -o addopts='' -ra --basetemp="$workdir/full" tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v5
uv run --no-sync --frozen --offline --no-env-file python -B -m pytest -p no:cacheprovider --tb=short -W error::FutureWarning -q -o addopts='' -ra --basetemp="$workdir/related" tests/agent_v5/test_project_management.py tests/agent_v5/test_regional_import.py tests/agent_v5/test_regional_library.py tests/agent_v5/test_regional_workflow.py tests/agent_v5/test_tracing_server_cli_v5.py tests/agent_v5/test_isolation_and_security_v5.py
uv run --no-sync --frozen --offline --no-env-file python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-v5-segment-20261216"></a>

## 2026-12-16　Phase F 地区项目按路段排序与逐单元计价

**导入与实施条件**　「项目库排序与计价」按最新年度检查方向、起终点、技术等级和路面类型。无车道时保留方向和桩号区间，结构未知时保留空值。缺车道、结构或可算面积的单元仍可参与需求排序，不能生成计价选项、连接施工段或分配预算。原有重复主键、位置冲突与 PCI 校验继续生效。操作见[项目库说明](agent_v5_five_year_planning.md)。

**排序与复核**　年度与五年明细和 CSV 展示初筛优先级，先按首次需求年，同年先列安全专项复核，再按触发时 PCI 升序，同分并列。单独的 SMAA-2 只比较符合预防养护矩阵的候选。共享适配器默认仍要求车道，只有地区排序显式允许缺车道，每个无车道单元独立，不生成相邻施工关系。大候选池分批生成相同随机序列，保留每次全部候选的名次，按需计算各名次概率。三种权重设置均与原算法逐项对照。

**离线核验**　临时目录内以五张年度表执行上传、逐表匹配、重建应用、复用暂存、确认、年度及五年预览、保存与导出。合并 115,688 行，最新年 32,724 条可初筛，计价基础字段齐全 0 条，支出 0 元。按默认条件 14,501 个预防候选完成 10,000 次抽样，接口首查约 52 秒。原始工作簿摘要未变化。合成混合数据验证其他单元仍可计价和施工。没有向外部模型发送数据，未代用户创建正式项目。

**验收与运行**　七目录 701 项通过（195.08 秒）。[原清单与原适配器快照](../archive/pre_agent_v5_segment_20261216/SHA256SUMS)逐件校验通过。主线 205 项，Phase E 376 项、F0 九份 830 项及未暴露基准 74 项无漂移。更新清单后旧进程因仍加载旧摘要，健康检查短暂返回 500。在无活动连接时由原 launchd 服务正常重启，约 3.8 秒恢复，沿用 live / Pro。暂存、项目文件、会话列表和调用账本摘要不变，六个前端文件与工作区一致。未操作用户的浏览器。后续计价需在新版本中补齐相应单元的车道、结构及工程量依据。

### 复现

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
wd="$(mktemp -d /private/tmp/roadkg-lanes.XXXXXX)"
node --check app/agent_v5/app.js
node --check app/agent_v5/planning_ui.js
(cd archive/pre_agent_v5_segment_20261216 && shasum -a 256 -c SHA256SUMS)
uv run --no-sync --frozen --offline --no-env-file python -B -m pytest -p no:cacheprovider --tb=short -W error::FutureWarning -q -o addopts='' -ra --basetemp="$wd/full" tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v5
uv run --no-sync --frozen --offline --no-env-file python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-v5-portfolio-v2-20261217"></a>
## 2026-12-17　Agent V5.2 地区养护对策与四模型比选

**现场复核**　旧版地区项目库能给出需求初筛优先级。因完整计价字段为零，32,724 条需求全部待核。地区预测只接无新增养护路径，独立 PCI 诊断的工法范围另受历史样本约束。旧预览的参数、完整记录及 CSV 在本机留存，未覆盖任何原表和已保存项目库。

**本次实现**　[地区对策库与模型](../src/pavement_knowledge/agent_v5/portfolio_v2/)将病害、位置、数量与关联资料、经审核的工法规则和规范原文、报价与效果参数接到同一单元及年度。接入 39 个工法条目，20 项有审核路径、7 项有默认情景。按 JTG 5210、JTG 5110、JTG/T 5310、JTG 5421 和 JTG/T 5142-01 核对单元、质量目标、阈值、参考年限、衰减形式和效益计算。项目方案补录不改变规则审核状态。核对操作、模型、各参数口径和规范链接见[工作台说明](agent_v5_portfolio_v2.md)。

**工程与模型核验**　用独立临时副本分别生成、保存和重开四种模型的全项目五年预览。逐条对比 CSV、同年技术类别、单元互斥、工法来源和曲线，逐段复核方向、连续性、最短施工长度、进场费及逐年和期内预算。实际单元试算中，马尔可夫优先达标有 12,735 个单元满足两类同年可计价，拟安排 12,708 个、2,796 段、约 40.73 亿元。储备 14 个，待核 20,002 个。全部拟安排采用网级估算，27 个需另核病害预处理工程量和价格。35 个分组年度路率仍有缺口。2024→2025 年地区共同样本 13,119 对，四模型 MAE 8.496～8.887 分，R² 均为负。该回看不涉及替换论文的冻结样本。

**回归与运行**　首次联合回归发现 2 项图谱检索测试失败。已修正将抗滑等专项问题误分到通用工法简介的逻辑，保留原始测试。离线核对 39 个工法和 10 个具有关联的病害问答。Chrome 使用离线工作台和独立项目副本，验证对策证据、病害定位、模型回看、曲线及分项切换、补录、旧版隔离、保存、筛选、换页和窄屏显示。正式服务与单线程实验初次核对发现 Mac 数值计算顺序会影响两个施工段的归并。工作台、CLI 与复现脚本的启动入口已统一默认 Accelerate 设置，默认环境下重跑与单线程汇总逐字节一致。8782 正常重载后核对 live/pro 配置、7 份静态资源、工法库、已保存副本的单元曲线和共同样本。重载前后项目文件、暂存、会话列表、已有项目库及交互账本一致。未发外部模型请求。

**数据缺口**　优先核实封层罩面当地单价和效果资料、修复需求的分层调查、地方规划要求及交通量年份。缺带年份的日均车流及用户费用，低碳方案未找到满足共同改善下限的组合。未对这些目标补造参数。网级启发式搜索未证明全局最优。未代用户保存正式方案。

**复现命令**　运行时将 `PROJECT_ID` 设置为本机地区项目编号，`OUT` 使用本次独立的临时目录。没有向版本库写入项目原始数据、项目标识、会话或本机导出文件。

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
uv run --locked --no-sync python -B scripts/agent_v5/verify_portfolio_v2.py "$PROJECT_ID" --model markov --check-models
for model in exponential piecewise modified_s
do
  uv run --locked --no-sync python -B scripts/agent_v5/verify_portfolio_v2.py "$PROJECT_ID" --model "$model"
done
for file in app/agent_v5/*.js
do
  node --check "$file"
done
uv run --locked --no-sync python -B -m pytest -p no:cacheprovider --basetemp="$OUT/full3" --tb=short -W error::FutureWarning tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v5
uv run --locked --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

**验收结果**　最终七目录联合回归 728 项全部通过（203.01 秒），4 个前端脚本语法检查通过。Phase E 核验 376 项，主线 217 项，9 份 F0 清单 830 项及 74 项未暴露材料均无漂移。[上一版清单和校验代码](../archive/pre_agent_v5_portfolio_v2_20261217/SHA256SUMS)逐件核对通过。新清单摘要为 `51e4837253b5a9553a20f1a594d6be5707607f3b64c1510e6b88f9bfcac4d159`。原始资料和冻结研究结果保持不变。

<a id="agent-v5-decision-loop-20261217"></a>

## 2026-12-17　Agent V5.2 地区项目自主决策闭环

**使用范围**　[8782 工作台](http://127.0.0.1:8782/agent_v5/) 已导入的地区项目。新增[本地工具与决策逻辑](../src/pavement_knowledge/agent_v5/decision_loop_v1/)、[工作台对照与补录入口](../app/agent_v5/decision_review_ui.js)和[本机复核脚本](../scripts/agent_v5/verify_decision_loop.py)。使用、公式、阈值与价格来源、接受和停止条件见[决策说明](agent_v5_decision_loop.md)。

**工作流程**　计划模式在执行前展示授权范围。明确的表单和短指令由本地编排执行，复杂偏好可由 Pro 提议后交给人核对。先按起报年截断回看四个衰减模型与沿用上年，再把选出的情景送入普通试排与逐轮诊断。允许独立检验资金限制，不将超额结果混入建议。发现待核需求时，按本轮实际结果分别选取工法参数和调查样例，核对原表病害、调查行和已审核条款。追问复用同一会话已核验的回执，原始记录保持不变。补录后明确复算才能启用新建议，旧建议、同模型对照及另存项目库相互区分。

**地区副本复核**　在一个地区项目的五份输入文件副本上计算，运行前后核对文件摘要。两期共同实测配对为 4,171 和 13,119。默认马尔可夫、五年 PQI、优先达标，三轮工具执行包括一次回看、一次试排与诊断、两项并行回查。核对 32,724 条原始单元与 CSV，12,735 个单元有同年可计价双方案，12,708 个拟安排，14 个储备，20,002 个待核。原试排 2,796 段、4,072,888,111.25 元。保持原支出后未找到进一步改善。允许使用剩余额度时 798 次施工块调整涉及 799 个单元，均为同年更换工法，建议为 2,673 段、4,200,003,771.25 元。逐个核对原工法编号、方向、车道、最小连续长度、进场费、年度及总额，4 组变更样例的计价面积、单价、年限、恢复依据、前后 PCI 和目标指标轨迹与对应明细一致。清除预览缓存后再算，决策摘要相同。

**收益和限制**　路率缺口均为 35,618.746 公里·年，达到当前候选的乐观下界。均值缺口减少 1,106.821 分·公里·年，路况改善增加 2,083.246 分·公里·年，每万元费用现值的改善量下降约 1.85%。追加预算未消除工法限制。两类追查覆盖 15 处不同规则来源、13 行条件性调查备选和 3 处病因参考。封层罩面参数缺项涉及 4,104 个单元。修复养护复核涉及的缺口上界为 24,027.179 公里·年，仅支撑调查排序。网级搜索未证明全局最优，参考价格和效果参数只支持研究试算。

**逐年对照**　独立运行普通试排，再与回执的原试排逐年、逐组核对。7 个道路分组共 35 组年度结果的达标里程均未改变，累计同为 100,507.683 公里·年。支出按分核对后再换算，增加 12,711.57 万元。达标里程与路率缺口分别检查，测试覆盖超额达标及不同分组变化互相抵消两种情形。

**效果敏感性**　核对《养护措施费用.docx》的 CREF_013 和 CREF_019 原表，分别为约 32 元/㎡、70～75 元/㎡。对增加最多且有区间依据的 HET-P，按目录把 PCI 恢复比例从 90.2% 降到约 64.43%。在固定两套计划时，建议相对原试排的改善增量由 2,083.246 降至 182.579 分·公里·年。按下限重新比选后，该工法由 4,610 个单元变为 0 个，支出为 4,372,017,615 元，路率缺口为 35,626.095 公里·年。另在内存中以项目参数覆盖该比例，从头计算，采用量和全部共同指标一致。项目已录入本地 PCI 恢复值时，不自动借用参考区间。详见[参数、固定计划与重新比选](agent_v5_decision_loop.md#为什么要复核-het-p-的恢复比例)。

**交互验收**　临时离线 Chrome 验证桌面和 390 像素窄屏、任务范围、阶段进度、逐轮调整、PQI 与 PCI 对照曲线、工法依据、调查条件、参数定位、项目库预览、单路线年度指定负指数、500 万元改为 450 万元、复用结果及刷新恢复。系统 WebKit 在离线副本上验证了五个年度、五个模型选项（含自动选模）、效果下限对照、工法单价与恢复来源、参数定位和两组各三条曲线。独立合成项目在表单补入一套测试工法参数，7 个待核单元复算后全部有两类同年可计价方案，4 个拟安排、3 个储备，确认后在临时库另存成功。复杂偏好提议只做模拟 Pro 验证，未发外部模型请求，未在 Safari 实测。

**工作台更新**　正式服务由 launchd 监管。核对进程、启动参数和连接空闲后正常重载。核验 8 份静态资源，健康接口已启用自主决策，保留 live/pro 默认配置。重载前后 51 个项目文件、项目清单、5 个会话的列表、已存项目库索引和交互账本一致，额度保持 26 / 500。正式端仅做读取核验。未修改项目参数、正式会话或项目库。

**复现命令**　将 PROJECT_ID 和 PROJECTS_ROOT 指向本机地区项目编号和项目目录。验收使用现有副本及独立临时目录，未将本地工程数据或会话提交到仓库。

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
OUT=$(mktemp -d)
uv run --locked --no-sync python -B scripts/agent_v5/verify_decision_loop.py "$PROJECT_ID" --projects-root "$PROJECTS_ROOT"
for file in app/agent_v5/*.js
do
  node --check "$file"
done
uv run --locked --no-sync python -B -m pytest -p no:cacheprovider --basetemp="$OUT/agent_sources" --tb=short -W error::FutureWarning tests/agent_v5
uv run --locked --no-sync python -B -m pytest -p no:cacheprovider --basetemp="$OUT/full_sources" --tb=short -W error::FutureWarning tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v5
uv run --locked --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

**分目标复核**　相同五年范围和项目预算下，在独立离线会话中另试六种设置，按各自普通试排作对照。节约资金改动 9 个单元，名义支出减少 39.60 万元。路况改善优先改动 560 个单元，改善量增加 1,514.489 分·公里·年。高速优先时高速累计弥补缺口保持 1,209.971 公里·年，未观察到额外路率收益。净收益、交通服务、低碳三种目标分别返回用户成本与干扰费、带年份的匹配交通量、施工碳因子与共同改善下限的核对项，未擅自切换目标。参见[各目标代价与收益](agent_v5_decision_loop.md#换一个目标会怎样)。

**本机补充检验**　以下脚本和汇总仅保留在本机忽略的版本化验证目录 `results/research/agent_v5/decision_loop_v1/`。随机种子 20261217，六种目标共 432 个合成情景，431 个形成非空组合，1 个无安排。共检验 86,238 个候选调整，执行 391 次局部变更。逐轮完整重算，复核目标顺序、改善下限和原支出约束。随机检验只验证程序行为。

```bash
PYTHONPATH=.:src:tests/agent_v5 uv run --locked --no-sync python -B results/research/agent_v5/decision_loop_v1/stress.py
uv run --locked --no-sync python -B results/research/agent_v5/decision_loop_v1/compare_objectives.py "$PROJECT_ID" --projects-root "$PROJECTS_ROOT"
uv run --locked --no-sync python -B results/research/agent_v5/decision_loop_v1/sensitivity.py "$PROJECT_ID" --projects-root "$PROJECTS_ROOT"
```

**验收结果**　Agent V5 单独回归 488 项全部通过（143.58 秒），其中新增闭环测试 46 项。5 个前端脚本语法检查通过。七目录联合回归共 774 项，771 项通过、1 项失败、2 项准备阶段出错（206.91 秒）。三项均为原有盲评表工具依赖，见下文。Phase E 核验 376 项，主线 232 项、诊断 170 项、历史 Agent 28 项、客户端校验 751 项、9 份 F0 清单共 830 项和 74 项未暴露材料均无漂移。[上一版清单与校验代码](../archive/pre_agent_v5_decision_loop_v1_20261217/SHA256SUMS)按原件保留并核对。本次登记更新 25 项、新增 15 项，主线清单 SHA-256 为 `38271da78d66830df969cde696ba6847067d4c118f1de4c64c6643cf96321dd5`。后续工程核验需要有出处的地区工法报价、调查及效益参数，暂不具备将情景结果认定为实际工程效益的条件。

**联合回归的环境差异**　宿主电子表格插件版本 `26.1216.10124` 缺少旧版 `container_tools`，Phase E 的三项合成盲评表测试在 [sheet_tools](../src/pavement_knowledge/thesis_evaluation_v3/blind_pack.py#L115) 定位格式化和检查脚本时中断。在本次修改前的 `3a12de4` 独立副本中复现了相同的三项错误。以此前已生成的纯合成表重新核对顺序反转、一致性统计、缺项及重复文件拒绝逻辑均通过。新版宿主上的格式化步骤仍未通过，未替换工具或修改已冻结盲评包。

<a id="agent-v5-slash-20261217"></a>
## V5.2 对话快捷命令（2026-12-17）

侧栏移除快捷任务。在「决策对话」输入 `/`、`／` 或点击输入框左下角的 `/` 按钮。输入关键词按任务名称筛选，名称无匹配时再查完整问句。方向键选择，回车执行，Esc 收起。普通问句中的日期和规范编号仍按原文处理。菜单和新会话示例沿用同一份项目任务清单。地区项目的 `/自主决策` 先打开目标设置，其他命令按当前对话配置发送对应问题。

用临时项目和离线服务在系统 WebKit、Chrome 核对地区项目的 8 项任务、全角斜杠、方向键和自主决策表单。Chrome 另核对切换项目、输入法选字、未知命令、单次发送路况评价，以及 320、390、760 像素宽的窗口。测试没有调用外部模型。旧主线清单和校验代码保存在 [版本快照](../archive/pre_agent_v5_slash_commands_20261217/SHA256SUMS)。

`node --check app/agent_v5/app.js` 通过。用 `uv run --locked --no-sync python -B -m pytest -p no:cacheprovider --basetemp="$OUT/agent" --tb=short -W error::FutureWarning tests/agent_v5` 在独立临时目录运行，489 项通过。登记前后运行 `uv run --locked --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only`，232 个活动文件及历史校验均无漂移。8782 正常重载后逐一核对 8 个静态文件，3 个项目、5 个会话、保存版本及调用额度均未变化。

<a id="agent-v53-20261217"></a>
## Agent V5.3 地区规划与人工确认（2026-12-17）

地区规划默认进入[有步数上限的决策循环](../src/pavement_knowledge/agent_v5/agentic_v5_3/loop.py)。14 个工具与 6 个技能共用已有计算引擎。参数保存后复读版本，中途可选约束，推荐理由逐项绑定本轮回执。反事实不入候选池，候选须人工预览后另存。固定计划改善增量降幅超过 50% 时强制预警。缺少匹配的恢复区间时保留原试排，拒绝将虚构降幅或零值当成试验结果。

Agent 回归 **520 项全部通过**（153.80 秒），含 [V5.3 专项 31 项](../tests/agent_v5/test_agentic_v5_3.py)。6 个前端模块通过 `node --check`。用 FastAPI TestClient 和临时离线服务的 DOM 测试核对参数卡、实时进度、证据链接、主备选预览、排除高敏工法生成 C3、CSV 下载及普通查询。

离线和模拟 HTTP 回放各 30 题、53 轮，均为 19 通过、0 失败、11 题（15 轮）待人工复核。逐题状态及逐轮检查与 V5.2 地区规划回放一致。模拟请求 72 次，真实外部调用均为 0。报告仅写入各自临时目录，未重启正式 8782 服务。

[升级前快照](../archive/pre_agent_v5_3_20261217/SHA256SUMS)与升级前两份原件逐字节一致。主线更新 29 项、新增 15 项，共 247 个活动文件。保留原 169 条归档摘要，新增 3 条快照摘要。清单 SHA-256 为 `854fafc3a8f326d1fb90889cc30bed05c2d9965fccde73977b1f503c252e2545`。Phase E 核验 376 项，主线和 Phase E 均为 `drift=[]`。9 份 F0 清单共 830 项及 74 项未暴露材料通过核验。

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="$(mktemp -d)/v5_3" --tb=short -W error::FutureWarning tests/agent_v5
for mode in offline mock
do
  uv run --no-sync --frozen --offline --no-env-file python -B scripts/agent_v5/run_agent_v5_evaluation.py --split all --agents v5 --out "$(mktemp -d)/replay" --mode "$mode"
done
.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-v53-review-20261217"></a>
## Agent V5.3 评审修复与复验（2026-12-17）

**4 项 P1**　高速优先与原支出封顶同时生效时，基准试排即受原支出约束。核查数据、只给计划和暂不计算先于求解处理。预算与选模追问只回查同一会话、任务、项目、目标和版本的已核验回执。恢复人工确认时沿用原暂停轮次的模型配置，允许主动转离线，拒绝自动升档。

**9 项 P2**　不可计价时保留需求数，差值留空，单张需求清单可在中途确认后复核并给出补录建议。只有达标目标可放宽预算做反事实对照。模型摘要保留人工分支与各候选约束，碳排放、净收益和交通服务改善量按各自单位对照并核验。追溯样例遵守工法排除条件。回收站项目的进度接口返回 404。工作台按已提交的会话状态区分回滚和步数用尽，每次工具调用独立绑定回执，失败项保留空位。

按[首次验收命令](#agent-v53-20261217)复跑，Agent 全量 **546 项通过、0 失败**（162.95 秒），含 [V5.3 专项 57 项](../tests/agent_v5/test_agentic_v5_3.py)，较上次新增 26 项。6 个前端模块逐一通过 `node --check`。FastAPI TestClient 与临时服务的 DOM 联测覆盖确认、追问证据、原任务范围恢复、部分候选预览、CSV 下载和排除高敏工法再试排，未自动保存项目库。

离线与模拟回放各 30 题、53 轮，均为 19 通过、0 失败、11 题（15 轮）待人工复核。逐题状态、逐轮检查与 V5.2 及 `16b3179` 一致。模拟请求 72 次，含 H12 预期拒绝 1 次。真实外部调用 0 次。报告仅写入临时目录，未重启正式 8782。

主线更新 17 项，新增任务追问模块 1 项，共 248 个活动文件。172 条归档摘要和[升级前快照](../archive/pre_agent_v5_3_20261217/SHA256SUMS)保持原样。主线清单 SHA-256 为 `98a574200a409e6bdacc9a1605e845e51ccc8c995d5fb00339c865e58b312fa5`。Phase E 核验 376 项，主线与 Phase E 均为 `drift=[]`。9 份 F0 清单共 830 项和 74 项未暴露材料通过核验。

<a id="agent-v55-random-20261220"></a>
## Agent V5.5 随机评测与编排优化（2026-12-20）

依据本地 Agent 设计参考文档和已完成的固定开发评测，完成 V5.5 只读研究工作台的范围绑定、原件坐标保留、CSV/XLSX 别名冲突核验、分组统计、工作单约束重算、跨年诊断、资料核对、约束审计及条件判读。模型输入仅为本轮去标识化摘要，条件判读只能引用当前结构化证据，不能新增数值或事实。

每批不再使用固定 100 题。批次程序从已获准设计池随机无放回抽取 100 题，保存 seed、题单、输入摘要、代码 HEAD、历史重合和题族重合。R01 结果保存在仓库外受限目录并完成离线封存重放。运行核验为 100 题、99 个有效 Qwen 题、0 stop failure、151 次产品调用、152 轮、0 ledger gap。逐题开发审读结果为 A8、B3、C68、Q1、F12、E8，主要交付 11/100，未通过预设试用门槛。该批保留为开发失败样本，修复后必须重新随机抽取，不得重跑或挑选 R01 题目。

实测命令包括

```bash
PYTHONPATH=.:src uv run --offline --no-sync python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-v55.hmY7Wptz/full06 --tb=short -W error::FutureWarning tests/agent_v5
PYTHONPATH=.:src uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

Agent 全量回归在登记清单刷新前为 1382/1383，通过清单刷新后发布测试和 Phase E 核验通过。R01 受限归档 `verify_trials.py` 重放成功。剩余阻塞为独立道路工程师盲评、第二批随机稳健性和宿主电子表格插件缺失导致的既有 Phase E 三个格式化辅助测试，未修改冻结盲评资产。

<a id="agent-v55-r02-20261220"></a>
## Agent V5.5 随机评测 R02 与交付复核（2026-12-20）

R02 在 `438eb4a` 上从 400 道授权设计题抽取 100 道。与此前开发输入无重复，84 道来自已见题族。100 题全部结束，155 次产品调用均由指定内网 Qwen 有效返回，另有独立控制端调用 50 次。技术失败、项目写入、账本差异及未结算请求均为零。首审主要满足 22/100。独立复核 45 题，按已送达委托、末轮答复及附表留存 19 条勘误，最终主要满足 12/100，L1 必要核验 13/28。两处阻断为重复计量和逾期方案的误导性表述。首审接触控制资料的局限及大表口径见 [V5.5 说明](agent_v5_5.md)。本机受限产物在 `results/research/road_benchmark/qwen4_random_20261220_v1/R02/交叉复核_v1/`。归档与交叉复核均已重放，原首审保留。

参考《AI Agents in Depth》1.2.4、6.5.3、7.4.2、7.6.4、10.5.3 节，将主项识别与有界语义选择交给模型，计算、来源、变更与权限由程序保持。表格分离筛选与统计分母、分组排名和差值操作。新增资料与回执草稿、同口径分段复核、闭合假设校验及分段费用对照。单价、计量范围、覆盖数和目标量纲不明时保留单项底稿，暂停受影响的推荐或总计。候选清单独立登记，旧版与封存资产未变。

末轮复核修正只看原表及最新指定随件的范围、跨期同址重复、不同量纲比较、全幅与局部重叠计价和单价更正。独立 18785 工作台导入合成三行检测表和互斥工作单。Qwen 两次有效返回。经费从 50 万元降到 35 万元，覆盖优先由 B 改选 A，余量从 5 万元变为 10 万元。浏览器按项目恢复同一会话，回放前后首轮 CSV 相同，第二轮逐行核对余额，二次读取未增加模型调用。记录和截图在本机临时目录 `UI03`，测试服务已关闭。

验证命令如下，pytest 使用独立临时目录。Agent 回归 1520 项通过，离线浏览器测试 5 项通过。Phase E 主线登记 357 项、评估清单 376 项，均无漂移。下一批须先确定版本再重新随机抽题，不能沿用 R02 作为验收集。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src uv run --offline --no-sync python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-v55.hmY7Wptz/check.3PqOE6ej --tb=short -W error::FutureWarning -q tests/agent_v5 -o addopts=''
NODE_PATH="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules" node --test tests/agent_v5/test_v55_ui.mjs
PYTHONPATH=.:src uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

合成示例使用 `PYTHONPATH=.:src uv run --offline --no-sync python -B scripts/agent_v5/run_v5_5_server.py --state-dir /private/tmp/roadkg-v55.hmY7Wptz/UI03/state --port 18785 --mode qwen`。Chrome 首次验证脚本在第二轮同时命中结果表和差异表，改用表题定位后从已有历史回放完成检查，未重新提问。

<a id="agent-v55-r03-20261220"></a>

## Agent V5.5 随机评测 R03 与核验工具（2026-12-20）

R03 对 `1f66703` 重新随机抽题。100 题共 151 轮，产品 Qwen 调用 151 次，控制端 54 次，有效模型题数 100。异常、超时、跨项目写入、模型错用及未结算均为零。受限封存 1334 个文件，离线重放成功。本批 26 道 L1、45 道 L2、29 道 L3，主要交付分别为 20、14、13 道。三组并行首审后由不同评阅者交叉复核 61 题，最终主要交付 47/100。两处计价阻断，未达试用要求。首审、勘误、分路面补核及复核脚本结果见本机 `results/research/road_benchmark/qwen4_random_20261220_v1/R03/`。详见[批次说明](agent_v5_5.md)。仅使用已实际送达的信息，开发复核不能替代工程师盲评。

新一轮按《AI Agents in Depth》1.2.4、6.5.3、7.4.2 与 10.5.3 节拆分执行与验证。模型用受约束的任务列表发起本地逐段核查，不能提供未经核实的表值。修复工作单与通用计价争用范围、方向单价与分期预算、未来观测影响指定基期、变化趋势覆盖方向字段、四舍五入、分段阈值与缺方向。增加跨期情景和通行组织工具。单项费用、无效范围、计费期间、分档、小数与延期边界均先以合成样本复现。工作台补充核验表定位与移动端字段顺序。

全量回归初次运行期间更新了界面和候选清单。原进程持有旧摘要，触发封存检查失败。锁定最终清单并新开进程后，Agent 1590 项全过，用时 200.06 秒。浏览器 6 项通过，Phase E 登记 369 项、评估清单 376 项，无漂移。独立工作台的三轮合成委托、CSV 核对与会话回放见 [V5.5 说明](agent_v5_5.md)。本次未切换正式服务。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src uv run --offline --no-sync python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-v55.hmY7Wptz/check.GAw7RWxg --tb=short -W error::FutureWarning -q tests/agent_v5 -o addopts='' -x
NODE_PATH="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules" node --test tests/agent_v5/test_v55_ui.mjs
PYTHONPATH=.:src uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONPATH=.:src uv run --offline --no-sync python -B scripts/agent_v5/run_v5_5_server.py --state-dir /private/tmp/roadkg-v55.hmY7Wptz/UI04/state --port 18786 --mode qwen
```

<a id="agent-v55-r04-20261220"></a>

## Agent V5.5 随机评测 R04 与范围修复（2026-12-20）

R04 在 `dd33938` 上重新随机抽取，与上一批输入零重合。100 题共 152 轮，Qwen 产品调用 152 次，控制端 44 次，封存 1,343 个文件。项目写入、错模型、未结算、账本差和技术异常均为零。按实际送达委托与答复由单人核对。三份首审文件仅按题号分段。主要交付 69/100，完整 37/100，L1 核验 25/25，L2 主要交付 27/39，L3 为 17/36。8 道大表题可核字段 30/30。首次遇到的输入通过 6/19，已见输入 63/81。非独立工程师盲评。

两项阻断分别为候选被局部示例误裁、科目单价未按新值重算。未达主要交付和零阻断要求，不用本批题单补答。复核命令为 `uv run --offline --no-sync python -B "$B/程序/assess.py" R04 --check`，其中 B 为本机受限目录 `results/research/road_benchmark/qwen4_random_20261220_v1`。逐项材料、账本和原始导出仅本地保存。

依据《AI Agents in Depth》关于编排、工具边界和评估的章节，保留每轮一次结构化模型调用，按任务筛选核验目录，附加检查不再置于主结果之前。分离示例和检索约束，支持分段资金、寿命与补测情景。明确覆盖长度与计费分母、时间与空间变化、检测值与放行证据的边界。

验证使用 `uv run --offline --no-sync python -B -m pytest -p no:cacheprovider --basetemp=<独立临时目录> --tb=short -W error::FutureWarning -q tests/agent_v5 -o addopts=''`。首次出现一项旧版 V5.4 测试在 privacy 阶段提前拦截，单独复跑四个参数通过，原因尚未复现。未调整旧版或放松检查。补充等级配对分母用例后，全量 1,615 项通过。`node --test tests/agent_v5/test_v55_ui.mjs` 6 项通过。`uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only` 核对 371 个主线登记项与 376 个评估项，漂移均为空。候选登记摘要为 `619b3659ea7442468329ca4a7331c01296101658dcc330f2c2ca95fff9789e52`。

另用固定种子 10020743 合成 300 组输入，独立核对分配总额、合同边界、一组多指标推演和分段计价。临时 18788 工作台调用内网 Qwen 三次，50 万元选 B，改为 35 万元选 A，核验表含两项检查共六行，下载和会话回放通过。服务已停止。真实随机评测另起批次，不沿用该合成样例。

<a id="agent-v55-r05-20261220"></a>

## Agent V5.5 随机评测 R05 与事件范围修复（2026-12-20）

R05 使用 `d54c902`。100 题共 152 轮，Qwen 产品调用 152 次、控制端 47 次，封存 1,327 个文件。项目写入、模型错配、技术异常、账本差和未结算均为零。三组分段审读实际送达内容，主审复查有争议的项目，保留首审，未另改分。主要交付 66/100，完整 41/100，L1 核验 23/25，L2 主要交付 24/36，L3 为 19/39。首次输入 2/13，已见输入 64/87。8 道大表可核字段 62/62，点名字段 49/49。复核命令为 `uv run --offline --no-sync python -B "$B/程序/assess.py" R05 --check`，B 沿用上节本地路径。

一项阻断来自事故目标与原表完全不相交，却将五条原表记录列入事故评估。另见分项和合计报价误判冲突、可用经费确认后仍待核。未达主要交付和零阻断要求，旧批不补答。新开发版按《AI Agents in Depth》关于编排、工具接口与评估的设计，先约束证据范围，再由 Qwen 选主表、比较维度和核验动作。可行集合、差距、费用、事件与同址关系均留在本地复算。见[实现边界](agent_v5_5.md#r05-后的开发版)。

验证命令同 R04，Agent 全量 1,695 项、浏览器 6 项通过。Phase E 主线 386 项与评估 376 项无漂移，候选登记摘要 `aef0a93a5b725c3ceb4201168891f7160a4aa33bdcc9c176f605d3665af2ff14`。种子 630413071 生成 400 组输入，逐米集合复算交集，另核结余、日均影响累计和各维度差距，均相符。上轮 300 组合成算例复验通过。独立工作台 18789 的六次 Qwen 调用全部成功，预算 50 万元选 B，降到 35 万元选 A。验证三行差距表、六行核验表、导出、回放、桌面与手机宽度。另开会话先验零交集，再更正到覆盖 210 米，扩大至双向时明确下行无资料。临时服务已停，正式 8782 未改。

<a id="agent-v55-r06-20261220"></a>

## Agent V5.5 随机评测 R06 与变更核验（2026-12-20）

R06 使用 `4843563`。100 题共 149 轮，Qwen 产品调用 149 次、控制端 48 次，封存 1,370 个文件。未见项目写入、错模型、技术异常、账本差或未结算。三组首审主要交付 72，复查看到把同址相交当作复发，一题由 B 调为 C。保留首审及理由。最终主要交付 71/100，完整 49/100，L1 核验 24/26，L2 主要交付 26/40，L3 为 21/34。首次输入 0/9，历史已见 71/91。复核使用 `uv run --offline --no-sync python -B "$B/程序/assess.py" R06 --check`。

10 道大表首轮已覆盖字段 39/39，末轮 35/39，点名字段 30/34。一题追加年份未见，另一题提到未来补充资料时自动探针暂停四项，按路面分组一题超出探针能力。按实际送达原表另算后两题，13 项均相符，不改自动判定。一项阻断来自共享窗口缩短和新费用未定后仍沿用原可行判定及余款。本批未通过。

见[修复及使用边界](agent_v5_5.md#r06-后的开发版)。验证命令同 R04。Agent 全量 1,777 项、浏览器 6 项通过，Phase E 主线 398 项与评估 376 项均无漂移，候选登记摘要 `db002884f5978f578d6c7d9c008d603230e003347c2aecfb282acb7bc9912a65`。种子 54077819 的 450 组合成输入逐项核变更与撤销、区间并集、历史差分和病害计价，另复验前两版 300 组与 400 组。临时 18790 工作台实测内网 Qwen 12 轮，含预算、事件交集、审阅、导出和回放。增费待核时余款为空，缩窗后暂停优选，补齐两项增费后试算余 0.5 万元，恢复原条件后余 5 万元。临时服务已停，正式 8782 未变。

<a id="agent-v55-r07-20261220"></a>

## Agent V5.5 随机评测 R07（2026-12-20）

R07 使用 b5e7312，种子 da95c8361fd783936e1a86b91e9433a3540fbd9abecdc6eb03fbe2c36a117027。100题共148轮，Qwen 148 次、控制端45次，项目写入、错模型、异常、账本差和未结算均为零。A34、B22、C42、E1、F1，主要交付56/100，完整34/100，L1核验25/26，阻断2项。8题首次输入，92题历史已见。4组大表28/28字段复算一致。R07未达主要交付和零阻断门槛。

第61题统一使用单车道修补单价，未按桥梁/路基差异化报价口径核算。第91题 K1000至K1001单位未确认却列出全记录缺测率。两项保留E，不补答、不改判。第93题未把封闭假设递推为可复核结果，记F。此前代码修复的费用待核、共享窗口、参照年、病害分项计价和交接版本均通过离线及临时18790真实Qwen验证。

## Agent V5.5 随机评测 R08 与候选版复核（2026-12-20）

R08 在 `7e929ce` 上重新随机抽取 100 题。种子为 `07aa0f74eddde6b4cad976792dc9c49d510f59793129c2e3bfe91efad899b480`。内网 `qwen4-35b-a3b` 产品调用 152 次，独立控制端 45 次。技术异常、模型错配、项目写入、未结算和账本差均为零，1,388 个文件封存。执行 `uv run --offline --no-sync python -B "$B/程序/assess.py" R08 --check` 核验本机 `results/research/road_benchmark/qwen4_random_20261220_v1`（下称 `$B`）。三段首审及七条勘误均保留。第 4 题 C 调为 B，第 61 题 B 调为 C，其余五题仅补正证据。最终 A29、B28、C42、F1，主要交付 57/100，L1 必要核验 26/26，阻断 0。大表首轮 55/55，末轮 51/55，点名 42/46。单独复算第 61 题的四个数值均相符，保留原探针待核标记。上一批重合为零，但历史已见 95 题，不能据此估计未见题泛化能力。主要交付低于试用门槛。

第 99 题原版已经给出年度推演和初投，主要遗漏为年度额度和风险取舍。复查 `44a15bf` 时发现新增分支与已有计算重叠。现将生命周期交给同一工具，按命名工法匹配衰减率和报价，核对桩差和跨年长度，年度报价只计一次。另补充结构分项报价、短桩号单位澄清、分项排序、工法及分期对照、交通系数单位敏感性和交互图。详见 [使用说明](agent_v5_5.md)。

使用隔离目录在 18791 端口接入内网 Qwen，以合成表验证改价、年度上限和交通修正。两方案初投从 12、23 万元变为 10、23 万元，额度由 23 调至 12 万元后分别余 2、超 11 万元。两份 CSV 均为 26 行。两个视口、年份滑杆、历史回放与交通增长率变更均通过。四次请求正常，临时工作台已关闭，未切换 8782。随机合成复算种子 2026122009，四组各 250 例通过，覆盖 12,854 行递推、计价、分项和恢复效果。合成检查独立于 Qwen 抽样。

验证使用仓库外独立临时目录。运行 `uv run --offline --no-sync python -B -m pytest -p no:cacheprovider --basetemp="$D" --tb=short -W error::FutureWarning -q tests/agent_v5 -o addopts=''`。开发中一次在测试进程尚未退出时更新候选清单，导致该次运行 161 项失败、12 项异常，旧进程报告清单摘要已变更。固定清单后新进程全量 **1,835 项通过**，V5.5 专项 1,096 项通过。未修改上游清单或略过完整性检查。`CHROME_CHANNEL=chromium node --test tests/agent_v5/test_v55_ui.mjs` 使用临时 Chromium，7 项通过。`uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only` 核验主线 406 项、评估 376 项，均为 `drift=[]`。候选清单摘要 `d04bc5ce47a061ec74d4df99d07501eb56018d11e0083633d50c89d7d4e041d1`。下一步按既定规则重新随机抽取 100 题，不重复执行 R08。

## Agent V5.5 随机评测 R09 与主项核验（2026-12-20）

在 `264af84` 上用 `qwen4-35b-a3b` 抽取并运行新一批 100 题，种子 `40bac2d858c9b0bc1b1f1ba0cf5975f0dab48d3ecdb643ac38d4a6551bd7bbbe`。运行 `uv run --offline --no-sync python -B "$B/程序/assess.py" R09 --check` 核对本机 `results/research/road_benchmark/qwen4_random_20261220_v1` 下的归档。主模型 161 次，控制端 67 次。A37、B23、C39、Q1、F0、E0，主要交付 60/100，L1 必要核验 22/24，无阻断或技术异常。保留三段首审及两处证据勘误。大表 28 项可核字段相符，但第 51 题原分级优良率未交付且不在旧探针内，大表与主项两项均未过门槛。历史已见 97 题，不作独立泛化推断。细节见 [V5.5 记录](agent_v5_5.md)。

候选新增一次模型调用内的主项选择、逐行配对与核验、分用途资金冲突、现金流比较、指定桩号交集、跨年窗口、口述分项及复测计划。原始数据和旧批次均未改动。新版核对程序 `large_check_v3.py`、`readback_v3.py` 在本机单独留存，用 `large_check_v3_tests.py` 核原始分级、分子、有效分母、配对及异常输入，14 项通过。各批继续沿用同一试用门槛。

开发验证使用独立临时状态、模拟传输和合成表。以下命令在 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src` 下执行，`$D` 每次指向独立临时目录。

- `uv run --offline --no-sync python -B -m pytest -p no:cacheprovider --basetemp="$D" --tb=short -W error::FutureWarning -q tests/agent_v5 -o addopts=''` 全量 1,938 项通过。单独运行 `tests/agent_v5/test_v55_*.py` 1,199 项通过。
- `CHROME_CHANNEL=chromium node --test tests/agent_v5/test_v55_ui.mjs` 在隔离浏览器通过 8 项。临时 18792 工作台用真实内网 Qwen 调用 4 次，账本均正常，观察到非零纵缝与原始零值分开，口述减原表 PCI 为 1、RQI 为 −2。首次下载定位脚本超时，修正测试选择器并重新选择同一临时项目后，验证 CSV、撤销两项及重新载入，覆盖 1366 与 390 视口。未重答已有样本。工作台已关闭，8782 保持原状。
- 两组独立措辞的合成委托各有 7/8 选中预期主项。第一组遗漏调级，第二组遗漏病害处置。后补交付核验，合成用例和上述工作台已验证。该记录不计入随机评测。
- 在本机临时目录运行 `uv run --offline --no-sync python -B "$H/independent10.py"`，种子 2026122010，以整数栅格、分级计数、直接枚举及剩余额度分别复算 250 组，共 1,000 组通过。
- `uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only` 主线 417 和评估 376 项均无漂移。V5.5 候选清单摘要 `091ba810d71d5d21e76c10e40717f9d2bf2537c79b49a88073a974ccc137ce2b`。下一轮以新提交重新锁定随机样本。

<a id="agent-v55-r10-20261220"></a>
## Agent V5.5 随机评测 R10 与任务交接（2026-12-20）

提交 `49d1a85`，每批独立随机抽取 100 题。运行 `uv run --offline --no-sync python -B "$B/程序/assess.py" R10 --check` 核对本机 `results/research/road_benchmark/qwen4_random_20261220_v1` 的归档。内网 Qwen 156 次调用，99 题有有效响应，无技术失败、阻断或未结算。A52、B17、C28、Q1、F1、E1，主要交付 69/100，L1 必要核验 23/23。历史已见 97 题。末轮分向统计自动核验 38/54，另 16 项另行回算原表相符，范围追加的证据不足，未改原判。主项、大表均未达标。三段首审、逐题复核及 `原表独立复算补记.json` 只留在本机。本批逐题位置、缺失表示限制及下一版分工见 [复核说明](agent_v5_5.md#r10-随机评测)。

按第 1 章的混合编排、第 2 章的有效上下文、第 4 章的任务工具以及第 7、10 章的任务级复核与交接组织后续实现。先限定工具，再由模型选取，补核明确委托并按实际输入逐行验收。主项和工作单在同轮分别绑定证据。两项合成复现曾触发引用缺失，现已通过。另补计量条件继承、工序关系、逐项验收、双向假设边界、延期损失、次年调查、排查资源及专项支出复核。

- 运行 `uv run --offline --no-sync python -B "$H/independent11.py"`，固定合成复算种子 2026122011，以整数分值、逐年扣减和双向同址配对独立复算 1,200 组阈值、300 组等待期、300 组现场排查，全部通过。该种子仅供合成回归。
- 内网模型 10 个合成委托均收到有效响应，9 个主项选择与预期一致，另 1 个病害补调由本地补核。临时 18793 工作台另发 4 次合成请求，共 2,308 tokens，账本均正常。验证阈值更新、撤销、缺失方向、等待损失、键盘聚焦、CSV 下载和重新载入。临时服务已关闭，正式工作台未改。
- `CHROME_CHANNEL=chromium node --test tests/agent_v5/test_v55_ui.mjs` 离线 8 项通过。Phase E 的 `uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only` 主线 426 和评估 376 项均无漂移，候选清单摘要 `e89c0e0049295b1753cbbeaed9bcc94151003eb735d341ce0bdb4d58a4e5a835`。
- 在 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src` 及独立临时目录下运行 `uv run --offline --no-sync python -B -m pytest -p no:cacheprovider --basetemp="$D" --tb=short -W error::FutureWarning -q tests/agent_v5 -o addopts=''` 全量 1,980 项通过。单跑 `tests/agent_v5/test_v55_*.py` 共 1,241 项通过。下批按新种子抽样，不重答旧批或调换试题。

### V5.5 R11（2026-12-20）

`bd7fd94` 随机 100 题，A53、主要交付 69，必要核验 29/29，分向 61/61，阻断 0。未达标。分开引用行与施工范围，补充缺段、同址跟踪及预测隔离。`pytest tests/agent_v5` 2,063 项、浏览器 8 项通过，Phase E 无漂移。[命令、产物及下一轮依赖](agent_v5_5.md#r11-后的验证)

### V5.5 R12（2026-12-20）

`3e277f0` 随机 100 题，A47、主要 68，L1 15/17，分向 56/56，阻断 0。未过。改进空筛选、补测、分项查因与费用时点，Agent 2,113 项、浏览器 8 项通过，Phase E 无漂移。[核验记录](agent_v5_5.md#r12-后的验证)

### V5.5 R13（2026-12-20）

`7f765b4` 随机 100 题，A61、主要 77，L1 32/33，分向 23/23 另 1 题未覆盖，阻断 0，未过。改进阈值、桩号基准、工艺和截面比较。Agent 2,135 项、浏览器 8 项通过，Phase E 无漂移。[命令及复核](agent_v5_5.md#r13-后的验证)

### V5.5 R14（2026-12-20）

`e5ef293` 随机 100 题，A63、主要 76、L1 必要核验 24/24，分向 36/36，阻断 0。达到研究辅助试用门槛，1 题错筛。补充分类范围与跨段组合，Agent 2,176 项、浏览器 8 项通过，Phase E 无漂移。原批不改，新版另抽。[命令及复核](agent_v5_5.md#r14-后的验证)

### V5.5 R15（2026-12-20）

`e46413a` 随机 100 题，A59、主要 73、L1 必要核验 21/21，阻断 0。分向末轮自动 52/64，另核原表 64/64 相符，未回填，本批未通过。已拆分设施变更与检测统计，增加基准复核、跨指标临界降幅和缺项影响。Agent 2,237 项、Chromium 8 项通过，Phase E 无漂移。新版本另抽样。[命令及复核](agent_v5_5.md#r15-后的验证)

### V5.5 R16（2026-12-20）

`4eac40c` 随机 100 题，A52、主要 68、L1 必要核验 21/21、分向 36/36，阻断 0。主要交付未过，1 题复核表未同步收窄。已统一显式分值范围，补充口述均值复算、分段通行分级、方案换段费用复核和预算可行区间。Agent 2,281 项、Chromium 8 项通过，Phase E 无漂移。原批不重答，新版另抽。[命令及复核](agent_v5_5.md#r16-后的验证)

### V5.5 R17（2026-12-20）

`e564890` 随机 100 题，A52、主要 67、L1 必要核验 25/25、分向 37/37，阻断 0。未过主要交付门槛，1 题推荐了范围外方案。已分别绑定方案范围、点选和基准，补充经费位次、等待暴露、独立工法情景、交接状态和分工序占道复核。Agent 2,349 项、Chromium 8 项通过，Phase E 无漂移。保留原批，改动后另抽。[实际命令、核算和限制](agent_v5_5.md#r17-后的验证)

### V5.5 R18（2026-12-20）

`30b86fb` 新随机 100 题，A50、主要 71、L1 必要核验 27/27，阻断 0。分向末轮自动 30/42，未达到 90%。另核 42/42，未回填。保留一题范围外推荐的原始错误。已统一年内交接范围，分开重点、点选和基准，补齐日期差异核验、相邻年度筛选、交通压力试算和串行补测等待代价。专项 1,642 项、全套 Agent 2,381 项、Chromium 8 项通过。Phase E 无漂移。下批重新抽样。[命令、材料与限制](agent_v5_5.md#r18-后的验证)

### Agent V5.5 R19复核后修复（2026-12-20）

R19 已封存，开发团队复核为 A47、B14、C38、Q0、F0、E1，主要交付 61/100，L1 为 27/28，分向大表 37/37 可核字段相符。R19 未达到主要交付 70/100，按规则保留，不重答或重抽。新增修复测试覆盖显式摘录行号唯一绑定、历史取样方案点选与缺件、病害和交通干扰分别排序、利益方异议登记。V5.5 测试 1,669 项通过。后续需先完成全项目验证、提交推送，再抽取 R20。

### 2026-12-20　Agent V5.5 R20 诊断与交付核验

- R20 有 1 笔未结算，未补答或伪造封存。基于实际送达的 153 轮记录勘误 13 项，主要交付由 71 调整至 79，L1 必要核验 26/26。该批只计曝光，不能用于验收。[诊断口径及限制](agent_v5_5.md#2026-12-20-r20-中断诊断与改进)
- 混合项目导入与旧项目读取前校验项目键。分组、跨期、初筛和模型证据按检测及评分口径隔离。区段重叠单独复核，台账保留全部行号。两段错峰试算分开核工期、车次、费用与等待损失。调查和中修按角色计算费用、工期及条件性盈亏平衡。工作台支持键盘跳转和原位风险提示。
- `uv run --offline --no-sync python -B -m pytest` 配合独立临时目录和仓库警告参数。专项 `tests/agent_v5/test_v55_*.py` 通过 1,797 项。固定版本全仓 `tests` 通过 2,819 项，1 项失败、2 项初始化错误，均来自 `blind_pack.sheet_tools()` 查找旧版电子表格插件 `container_tools`。本机版本 26.1218.11356 未包含该目录，历史环境差异已有记录。未修改盲评包或 Phase E 工作簿生成逻辑。此前一次联合测试期间更新了候选清单，该次进程的旧摘要与磁盘不符，固定版本重跑后已无此项错误。
- `node --test tests/agent_v5/test_v55_ui.mjs` 通过 8 项。临时回环服务 18821 使用两份合成表和四个会话。内网 Qwen 8 次均成功，共 5,027 tokens。错峰车次依次为 3,000、2,000、3,000。CSV 和 JSON 的数字一致，HTML 完整表可打开，1366 与 390 像素逐格验证预览、正文、键盘焦点与刷新。重启后 8 轮原始结果一致，混合项目导入被拒且项目清单不变。已关闭临时服务，未重启 8782。
- 临时独立复算脚本 `independent21.py` 以种子 2026122021 验证 600 组区间并集、5,773 条记录的重叠状态、600 组调查比选、1,200 种错峰顺序、300 组同口径与 300 组异口径推演，全部相符。分向与可见数字核验脚本另有 38 项合成回归。通过 `uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only`，主线 468 项、Phase E 376 项无漂移，V5.5 候选清单摘要 `d6764ed5287dea7c714981a573d77839df6c99aa0e651f15d2289de8fd22b4fa`。
- 下一批使用独立受限目录和账本，保留旧抽样驱动，事先核验新版驱动及原评分程序。完整运行、字段复算和逐题复核均须单独通过。

<a id="agent-v55-r21"></a>
### 2026-12-20　Agent V5.5 R21 达到本地辅助试用门槛

**结论**　`4516e66` 通过本批预先约定的技术、来源、阻断、主要交付、基础核验和大表字段检查。可由经办人在本机进行原表核对和条件试算。涉及分期取舍、评级贡献、验收与工程判断的结论须人工复查。停止本轮功能迭代，未启动下一批，未替换 8782 服务。[使用说明、分层结果和人审重点](agent_v5_5.md#r21-随机复测与试用范围)

- **抽样。** 排除 R20 后从 300 题中按新种子随机抽 100 题，无放回。种子 `e84b405dba438ac435ff1ec71e27b39f4e2eabd0e779afad46ca075b5478b59e`，题单 SHA-256 `bb1673af1d348cea8971f45eda431848816f5bb57669b654f6123080f298b867`。与上批名额、输入和题目摘要交集均为零。均在更早的开发轮次出现过，23 个关联簇中最大一簇占 76 题。结果限于本批开发复测。
- **作答。** 模型 `qwen4-35b-a3b`，上下文配置 262,144。100 个独立会话、151 轮，100 题正常结束。产品 151 次、138,603 tokens，控制端独立 48 次、43,846 tokens。错模型、账本差额、未结算、项目改动均为零。原始快照 SHA-256 `93c95b8ff17d7391abd97421d3d02d3b4e7366f2c1dff469594329c7001e5e15`，回读核对 1,388 件执行证据。
- **审读。** 三名 Astra 分组首审，另两名不看首审结论复核 24 题，3 处分档分歧由汇总人复查后维持原判。A55、B18、C26、Q0、F1、E0。主要交付 73/100，L1 必要核验 29/29，阻断 0。L2 主要交付 22/39，L3 为 22/32。大表首末轮各 41/41，点名各 32/32，业务主项只完成 2/8。开发团队审读不能代替独立工程师盲评。
- **补充核验。** 可见材料末轮复算和全轮 1,506 项关系检查未发现不符。基准 CSV 在挂载前将短横线与空白合并，单独用 8 行原始合成 CSV 确认工作台保留缺项标记及实测零。补充脚本、判分分歧、测试记录和合成演示等 32 件存入本机受限目录，文件清单 SHA-256 `123fe63294b8816739b0447a6ecf4f00b669cf53c56b61564c7b45f893e5fec5`。
- **回归。** 以下命令以独立临时目录执行。Agent 全套 2,536 项通过，其中 V5.5 专项单独执行 1,797 项通过。Chromium 8 项通过。真实内网 Qwen 工作台 4 个会话 8 轮通过，见上节合成演示。固定版本全仓 2,819 项通过，旧版工作簿测试 1 项失败、2 项初始化错误，本机缺 `spreadsheets/container_tools`。Phase E 只读校验主线 468 项、评估 376 项、九份 F0 及未暴露基准，无漂移。未修改冻结代码或盲评包。

界面测试使用已安装的 Playwright。运行时 `NODE_PATH` 指向包含它的 `node_modules`，`PLAYWRIGHT_BROWSERS_PATH` 指向该版本的 Chromium 缓存。

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src
uv run --offline --no-sync python -B -m pytest -p no:cacheprovider \
  --basetemp="$(mktemp -d /private/tmp/roadkg-v55-check.XXXXXXXX)" \
  --tb=short -W error::FutureWarning -q tests/agent_v5
CHROME_CHANNEL=chromium node --test tests/agent_v5/test_v55_ui.mjs
uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

评测目录 `B=results/research/road_benchmark/qwen4_random_20261220_v1`，程序目录 `P="$B/程序_v2"`。本批依次执行抽样、挂载、项目准备、锁定、作答、独立账本检查、归档、回读、逐字段复算、可见材料导出及交付审读。复核命令为 `uv run --offline --no-sync python -B "$P/assess.py" R21 --check`，已与独立分组汇总核对。`randomize.py --verify`、`verify_trials.py` 及 `shasum -a 256 -c "$B/R21数值程序.sha256"` 均通过。下次若另行授权开发，保留本批并另抽新样本。

### 2026-12-20　V5.5 原表上传上限

- [8785 工作台](agent_v5_5.md#使用入口)的 CSV、XLSX 单文件上限由 20 调至 100 MiB。页面通过健康接口读取后端限制。请求体另留 64 KiB 表单空间，文件内容独立计量。XLSX 展开上限由 100 调至 500 MiB。补充资料仍限 10 MiB，DOCX 展开上限仍为 100 MiB。保留单表行列和单元格限制，超限时显示具体原因。
- 临时离线服务 18835 及 Chromium 实传两份恰好 104,857,600 字节的合成文件。CSV 1,024 行、XLSX 2 行，均返回 200，刷新后可见。关闭服务后核对原件摘要与逐行读取结果。超限 1 字节在浏览器发送前被拦截，直接上传返回 413，项目数量不变。未调用模型或使用真实项目做测试。
- 沿用上节临时目录与 pytest 参数，`tests/agent_v5/test_v55_*.py` 通过 1,800 项，`CHROME_CHANNEL=chromium node --test tests/agent_v5/test_v55_ui.mjs` 通过 8 项。仅登记 7 个变更文件，V5.5 活跃清单 SHA-256 为 `acc44efa72c9c21bef5cea976ff96167c21fc3f0bc73cdb6baca53bc3e725f24`。Phase E `--verify-only` 与改动前核验结果一致，主线及评估清单均无漂移。R21 保留原版本与原成绩。

<a id="agent-v55-multisource"></a>
### 2026-12-21　V5.5 默认导入助手、多工作表与对话编排

**交付范围**　[8785 工作台使用说明](agent_v5_5.md#导入多份检测表)。参考《深入理解 AI Agent》第 1.2.4、7.4.2、7.5.3 节，将受限工具选择、可复算的本机处理和人工确认分开。沿用原有项目和会话，正式 8782 服务及 R21 实验保持原样。本轮验证覆盖导入、清洗和多轮交互，没有产生新的随机测评成绩。

- **导入与确认。** 支持多选 XLSX、UTF-8 CSV，逐表选择或向现有项目追加。内网模式默认由 Qwen 判断表格用途、建议映射并指出核查重点。同批同格式复用分析。自动分析只发送通用词表命中的词、标准字段、结构信息与粗类型。手动复核经用户勾选后才发送所选列名，单次最多 12 列。模型不接收原件、文件名、表名、项目名或单元格内容，不能发布项目。可撤销建议或批量采用。离线或模型不可用时仍能手动映射和本机清洗。
- **清洗与来源。** 信息足够时自动预检，修改字段、年份、桩号单位或勾选后重新预检。按同一管理段、位置、方向、车道、年度与口径核对重复、互补、冲突与待核记录，分列空白、零值、缺测、不可用值及不同 PCI 口径。冲突字段不计入有效值，其他分项可继续使用。保留原件摘要、工作表、物理行号、指标原值和处理依据。点击「创建项目」或「确认追加」后重新校验整批原件与版本，通过后统一发布。旧版本对话和导出保留可读。
- **三问复现与修复。** 原会话三次模型请求均正常返回，主答逐字相同。旧交互客户端显式关掉思考，单次结构化选择沿用了旧任务。内网 Qwen 对同一道合成题在默认和显式开启时均报告 613 个推理 token，关闭时为 0。交互端现通过原生函数调用选择资料盘点、五年规划适用性评估或专项核算，依据当前委托、资料版本、范围与附件摘要判断能否复用，最多两次模型请求。显示工具、执行状态和推理用量，不留存思考原文。旧三问在隔离副本离线回放得到三种主答，从旧记录续问也恢复规划判断。原会话和账本摘要未变。
- **原件离线核对。** 在临时目录预览 127 份工程工作簿副本，109 份年度表默认入选，18 份基础资料未默认勾选。独立用 openpyxl 对照年份、起终桩、物理行号、标准 PCI 及适用的修补后 PCI 或 MQI 分值与等级。1、2、4、5 行表头分别为 35、33、6、35 份，全部相符。年度表 134,714 行归并为 74,048 条，归并减少 60,666 行，完全重复 0 条，冲突 320 条，另有 192 条待核。覆盖 6 个路线编码、7 个管理段，2020—2025 年同址相邻年 PCI 可比 57,845 对，口径变化 64 对未纳入。预检与临时确认结果一致，三问均无模型请求。全部原件前后 SHA-256 一致。该统计只含年度表，不能与包含基础资料的汇总行数直接相比。
- **内网合成验证。** 独立状态与账本中，6 组合成表用途判断符合预期，8 个有明确语义的陌生列建议正确，泛称列保留待核。两份同格式 CSV 仅调用模型一次，批量采用后预检保留 2 个实测零值、1 对跨年 PCI，确认前项目列表不变。Chromium 实测 2 份 XLSX 共 3 张表并追加 CSV，四轮问答分别用 2、2、2、1 次模型请求，另测专项原表核查、导出、历史恢复及手机显示。127 份同格式合成工作簿共用一次分析，预检、确认与后续查询均为 101,092 条记录、83,580 对跨年 PCI。100 MiB 的 CSV 预览返回 200，超出 1 字节的预览和直接导入均返回 413。以上为功能核验，不能外推为陌生工程表的识别准确率。
- **回归与完整性。** 6 个新增模块的专题测试 189 项通过，V5.5 专项 1,989 项通过，Agent 全套 2,728 项通过。上述范围有重叠。Chromium 14 项通过。活跃清单仅更新 13 项、新增 13 项，172 个既有产物摘要不变，V5.5 清单 SHA-256 为 `f9c93880d37ba34f8ef68ad7c16616aa12fae3259f247f14bd59583a053987c0`。Phase E 核验主线 481 项、评估 376 项、九份 F0 合计 830 项及未暴露基准 74 项，无漂移。后续新增表式仍需以原件核对列义、桩号单位与评分口径。

复核时每次 pytest 使用新的临时目录，浏览器环境沿用 R21 节所述已安装的 Playwright 和 Chromium。

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src
run_agent_checks() {
  uv run --offline --no-sync python -B -m pytest -p no:cacheprovider \
    --basetemp="$(mktemp -d /private/tmp/roadkg-v55-check.XXXXXXXX)" \
    --tb=short -W error::FutureWarning -q -o addopts='' "$@"
}
run_agent_checks tests/agent_v5/test_v55_{import_advice,multi_source,project_assessment,sheet_import,source_union,workbench_tools}.py
run_agent_checks tests/agent_v5/test_v55_*.py
run_agent_checks tests/agent_v5
CHROME_CHANNEL=chromium node --test tests/agent_v5/test_v55_ui.mjs
uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

<a id="agent-s01-review"></a>
## 2026-12-21　S01 沥青路面工作台交互评审

**交付状态。** [原型](agent_s01/index.html)与[验收指引](agent_s01/README.md)已完成离线检查，使用方式待负责人确认。[验收依据](agent_s01/baseline.md)列出五轮脱敏对话、历史成功对照、发布与在研版本差别以及六类成果的后续阶段。以 `ab4883b` 为发布基准，在 `codex/road-agent-s01` 隔离开发。独立评审页面位于 `docs/agent_s01/`，没有注册为现行工作台路由。

| 已核对的场景 | 可复现结果 |
|---|---|
| 多表导入 | 3 份合成表共 16 行。确认评分映射后拟新增 11 行。选定一项冲突值后为 12 行，另 2 行仅留来源，1 行待核，1 行排除。取消后 V1 实际新增 0 行 |
| 预测与回放 | 3 种记录各回放 5 轮。只评估时无预测曲线。V3 部分结果有 50 个年度值和 2 段缺项，V4 完整结果有 60 个值。返回旧版仍为 50 个，检查了每段的方向、桩号和逐年列 |
| 年度预算 | 15.5 万元选 A，9 万元选 B，回看原版保留 9 万元。18 万元可选两段，分别计一次进场费。包含 0、临界金额和无效输入检查 |

**离线验证。** 原型目录版和独立单文件版分别通过相同的 18 项 Chromium 用例。覆盖宽度 320、360、390、768、850、1024、1101、1366、1440 px。首轮检查发现嵌套原表关闭后，窄屏抽屉的返回焦点丢失，修复后上述宽度全部通过。已发布 V5.5 相关 Python 用例 331 项、原界面离线回放 14 项通过。此前用于核对基准的 29 项 Python 用例包含在 331 项中。未向模型发出请求，未运行新的百题评测。

**完整性核验。** S01 开工前原工作区有 12 个在研文件与 V5.5 清单不一致，另有无关 README 改动。原工作区的 `--verify-only` 因这 12 项返回失败。保留全部 13 个文件，按文件摘要复核。核验 S01 时使用隔离工作树的主线源码和本机原位只读材料，在临时副本运行原校验器，主线 481 项、独立诊断 170 项、Phase E 376 项及 9 份 F0 清单 830 项无漂移。该结论仅适用于发布基准加 S01，原工作区的试验差异仍在。未重建或更改任何清单。

复验时，在含本机原位材料的仓库根目录将 `ROOT` 设为该目录，将 `WT` 设为 S01 工作树。已检查两处 `archive` 的 Git 树对象相同且没有待提交修改。使用已有虚拟环境，测试会话放在临时目录内。下列命令省略了本机 Playwright 安装路径和日志重定向。

```sh
cd "$WT"
Q=$(mktemp -d)
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src UV_PROJECT_ENVIRONMENT="$ROOT/.venv"
uv run --offline --no-sync python -B -m pytest -q -o addopts='' -p no:cacheprovider \
  --basetemp="$Q/v55-tests" --tb=short -W error::FutureWarning \
  tests/agent_v5/test_v55_{action_dispatch,workbench_tools,import,import_advice,multi_source,project_assessment,sheet_import,source_union,worksheet,worksheet_revisions,worksheet_scenarios}.py
CHROME_CHANNEL=chromium node --test tests/agent_v5/test_v55_ui.mjs
node --test docs/agent_s01/review.test.mjs
node docs/agent_s01/bundle.mjs "$Q/S01.html"
S01_PAGE="$Q/S01.html" node --test docs/agent_s01/review.test.mjs
mirror=$(mktemp -d "$Q/verification.XXXXXXXX")
cp -R src scripts tests configs app docs ontology AGENTS.md PROJECT_CONTEXT.md README.md .python-version pyproject.toml uv.lock "$mirror/"
for d in data results databases archive; do ln -s "$ROOT/$d" "$mirror/$d"; done
(cd "$mirror" && "$ROOT/.venv/bin/python" -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only)
```

**停止位置。** 关闭原型即可退出，刷新会舍弃页面内的示例选择。回退时可在隔离工作树撤销本阶段的文档提交。既有工作台、服务、原始资料、历史版本和账本没有迁移。真实导入、预测运行、跨轮恢复与业务效果尚未验证。负责人验收并另行授权前不进入 S02。

<a id="agent-s02-workbench"></a>
## 2026-12-21　S02 沥青路况对话、任务记录和真实步骤

**阶段结论。** 已完成只读样例的技术验收，[启动和三条试用路径](agent_s02.md)供负责人复查。基于 S01 `27d6500` 在 `codex/road-agent-s02` 独立工作树实现。入口为 `scripts/agent_s02/run_workbench.py` 和 `app/agent_s02/`，后端为 `src/pavement_knowledge/agent_s02/`。结合设计文档第 13–18、25–28 页和工具专项方案 B1、B4、F1，采用一个主 Agent、本机受限工具、独立原表核验器和事务记录。前端用带游标的增量轮询，补齐事件序号后再显示当前轮次。

| 验收内容 | 观察结果 |
|---|---|
| 有成果 | 西段 2025 年上行 K12–K13 第 1 车道为 94.1 分，原表 west.csv J2。已核验取数成果按编号复用，未重查 B1。东段同位置为 81.2 分 |
| 只有评估或没有记录 | 西段 2025 年有示例归档评估，没有预测表。东段无对应记录。追问所有路段仍显示五年预测未生成，不返回其他类型的表 |
| 全表和单行 | 西段 2025 年 10/12，等权均值 83.12 分，区分空值、未检测、冲突和实测零。西段 2024 年全表点 J15，回看步骤后追问仍为 94.2 分，换到 2025 年为 92.8 分 |
| 中断、重试和迟到 | 同号同内容只执行一次，同号不同内容拒收。取消已发出的模型请求会等执行回执，保留已发生的费用。查询与回看互不抢占，旧范围不能发布到新修订。检查点变更、错行、错年份、撤权和版本变化均阻断相应交付 |

**内网实测。** 开发中使用两个合成问题，从 S02 编排调用已配置的 `qwen4-35b-a3b`。既有交互账本从 55/500 到 57/500，未新建额度。两次均收到原生 `tool_calls`，首轮复合问题选 B1、B4、F1，耗时 24.15 秒，后续“把刚才的检测值帮我抄出来”仅选 F1，耗时约 0.32 秒。两次共 753 个输入、107 个输出 token。原表、打开成果、步骤、缺失预测及离线重开五个动作均为零次新模型请求。该结果只验证本阶段关键路径，不能推断严格解码覆盖、通用问答准确率或真实工程效果。本阶段未启动新的随机百题测评。

**发布后复验。** `e9267bf` 快进到原工作区后，S02 的 166 项测试全部通过。原工作区的 `--verify-only` 与开工前报告相同的 12 个在研差异，额外差异为零，13 个原有文件按摘要逐一相同。用 Chromium 在临时状态下点击复合示例，经实际 HTTP 服务收到一次 Qwen 原生工具调用，耗时 27.15 秒，355 个输入、62 个输出 token，交付 west.csv J2 的 94.1 分和真实步骤。首次检查步骤回看时，测试脚本匹配到上一轮也有的文字，提前读取了旧轮次的请求数。核对本机记录后按轮次分别断言，保留原状态重启为离线服务，完成步骤回看、原行追溯、成果重开及刷新验证，四轮模型请求数依次为 1、0、0、0。开发及发布复验合计 3 次内网请求，全部返回 `tool_calls`，共 1,108 个输入、169 个输出 token，交互账本到 58/500。未重复执行首轮。最终启动 8786 时页面及项目配置接口返回 200，模式为 Qwen，含 2 个合成项目。

**发布验收。** Python 联合 2,161 项通过，含 S02 166 项、V5.5 1,989 项及历史发布完整性 6 项。Chromium 64 项通过，含 S02 模拟接口 30 项、真实 HTTP 服务与离线后端 2 项、S01 原型 18 项、V5.5 界面 14 项。真实本机服务用临时端口和状态，覆盖桌面与窄屏、重载、改年、多轮追问、追溯、排序和项目切换。网络断开、迟到、模型阻塞、暂停后重启与异常回执使用受控故障注入。已验证 48 个合成原表锚点。Ruff 0.14.10 检查通过，无项目依赖变动。

**清单。** 登记前原校验器仅报告隔离分支的 22 个新增文件。新建 `configs/thesis_evaluation_v3/mainline_agent_s02_sha256.json`，保持上一版 481 项和历史材料摘要原样，另固定上一版清单本身与 22 个新文件。只切换 `core/manifests.py` 的活动清单和固定摘要。原校验器检查主线 504 项、独立诊断 170 项、旧客户端 751 项、Phase E 376 项、9 份 F0 清单共 830 项，均无漂移。原工作区在开工前已有 README 和 12 个 V5.5 在研文件，未纳入本阶段登记和提交。零漂移结论适用于隔离发布版，保留在研差异的工作区仍会报告这 12 项。

**复验。** 使用仓库已有环境及本机 Playwright、Chromium。在含原位受控材料的仓库根目录设 `ROOT`，在隔离发布工作树设 `WT`。先确认两处 `archive` 的 Git 树相同且均无待提交变更。以下省略本机 Node 依赖路径和日志重定向。

```sh
cd "$WT"
Q=$(mktemp -d)
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src UV_PROJECT_ENVIRONMENT="$ROOT/.venv"
export S02_PYTHON="$ROOT/.venv/bin/python"
CHROME_CHANNEL=chromium TMPDIR="$Q" node --test tests/agent_s02/*.mjs docs/agent_s01/review.test.mjs tests/agent_v5/test_v55_ui.mjs
mirror=$(mktemp -d "$Q/verification.XXXXXXXX")
cp -R src scripts tests configs app docs ontology AGENTS.md PROJECT_CONTEXT.md README.md .python-version pyproject.toml uv.lock "$mirror/"
for d in data results databases archive; do ln -s "$ROOT/$d" "$mirror/$d"; done
cd "$mirror"
"$S02_PYTHON" -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
uv run --offline --no-sync python -B -m pytest -q -o addopts='' -p no:cacheprovider \
  --basetemp="$Q/release-test" --tb=short -W error::FutureWarning \
  tests/agent_s02 tests/agent_v5/test_v55_*.py tests/thesis_evaluation_v3/test_release_integrity.py
```

**停止位置。** 仅交付两个确认的合成沥青快照和只读工作台，未开启真实项目接入、导入或预测。已有 8782、8785 和原始资料保持独立。可关闭 8786 退出，在隔离工作树检出 S01 基准复核旧版。S03 需另行授权。

<a id="agent-s03-workbench"></a>

## 2026-12-21　S03 沥青检测资料导入、全量预检和版本回执

**阶段结论**　已完成沥青检测资料工作台的本机技术验收，等待实际项目试用。[本机启动和合成练习](agent_s03.md) · [验收设计](superpowers/specs/2026-12-21-s03-asphalt-import-design.md) · [实施计划](superpowers/plans/2026-12-21-s03-asphalt-import.md)。以 S02 的 `0432a04` 为起点，在 `codex/road-agent-s03` 独立工作树开发。按 Superpowers 的任务分解、先做失败测试、分项评审、跨模块终审和独立回归完成。前后端功能提交截至 `2239488`。新入口为 `scripts/agent_s03/run_workbench.py`、`app/agent_s03/` 和 `src/pavement_knowledge/agent_s03/`。按主方案第 05、18、27 节和工具方案 A1–A3，资料员先用本地解析与字段建议检查各表，明确确认后发布。B1、B4、F1 只读指定项目和版本的标准 PCI、原始证据及历史。

### 功能验收

| 检查 | 实测 |
|---|---|
| 盘点与清洗 | 两份 XLSX 和一份 UTF-8 CSV，16 行合成明细，另含说明和隐藏表。桩号含 K+m、米和公里。按表格说明核对并指定两处异名评分列后，新增实测 11、仅留来源 1、待核 3、排除 1。明确非沥青排除，材质空白留待核查 |
| 采信与追溯 | 上行同址两处 F2 分别为 87.2 和 83.1。选择前者后，新增实测 12、仅留来源 2、待核 1、排除 1，有效覆盖 12 车道公里。2025 年 12 个单元等权均值分别可为 89.48 或 89.14 分。逐一核对 14 处物理原格、原值和原件摘要。6 种文件顺序各验 3 种决定，结果与来源编号一致 |
| 全量与边界 | 250 组合成重叠区间用逐米枚举独立核对，随机种子 20261221。另将 60 份合成表打乱列序，切换三种桩号和两种日期粒度，种子 2026122103，360 个保留原格的身份、坐标和摘要一致。2,003 行中末尾零值重复、非沥青及待核均识别。实际 HTTP 上传 104,857,600 字节得到 200、全量 1,600 行，增加一字节为 413。另测两年共 24,000 行可查到 I12001。用同进程 TestClient 的一次观测中，全量预检约 0.84 秒、确认约 0.52 秒，含测试进程与读写的最高常驻内存约 965 MiB。该数字是一次本机观测。服务在分页前要加载完整版本，多文件和多次追加时的内存峰值、写锁时长仍需随实际规模评估 |
| 人工确认 | 分析、预检和取消均未建立正式项目。6 路并发同一确认只生成 V1。重启重提返回原回执。过期、改选、错项目、旧版并发、原件变化和事务失败均受校验。模拟模型迟到时人工改动和锁定保留，第二份结构未继续请求。重复分析同一修订共用一次资格。8 份不同草稿并发追加到 V1 时只有 1 份直接成功，其余 7 份重新预检后逐一提交。V1 至 V9 均可独立查询，重发早先的 V2 请求仍只返回 V2 |
| 追加与恢复 | V2 追加 2026 年 6 个单元，实测 0、86.2、92.8，均值 59.67，空白、未检测、未提供各 1。确认恢复 V1 后生成 V3，旧 V2 仍可查。同名项目的字典独立，未确认决定不进入字典，恢复版本同步恢复字段字典 |
| 单位与日期 | 两份 XLSX 一份仅标起点为米，另一份仅标终点为千米。补齐后有效覆盖 600 车道米。两种评分版本各单列，12 个原格逐一核验，空白、未检测、未提供和零分互不替代。检测日为 2025 年，资料所属年为 2026 年，分别保留 |
| 查询范围 | 本机日历年解释相对年份。显式年份先筛选再定位同桩号，严禁拿上轮成果回答另一年。99 个方向、桩号、年份、回看组合曾暴露 14 处异常，修复后全部通过。数值方向需显式表达或选择。回看保留原执行信息，当前回看与最初查询的调用数分开。终审复现原空间字段解绑引起的错误去重，修复后路线、管理段、方向、车道、检测批次及字典复用逐项验证通过。两窗口交替查全表与单条后，追问出处及步骤均绑定所打开的成果，仍可改查新年度 |
| 界面 | Chromium 从 320 到 1440 像素的八种宽度无整页横向溢出。桌面和 390 像素窄屏均从同一组三份原件走完映射、冲突采信、确认、重启、两处原格、追加、恢复和旧版重读，各 56 个 HTTP 请求。模拟建议须点击采用，取消后正式项目为零。另验 108 条记录三页，重启后重做预检，最新年仅缺测，上一年 107 条均值 85.20，I108 为零，单条追问、解除限定和历史回看一致。已修复断线后仍使用旧草稿目标、恢复失败提示、单端无单位、空白原格显示及编辑焦点。界面检查含键盘，未做实体读屏设备验证 |

**内网 Qwen**　仅用合成输入和独立临时草稿。沿用 S02 的本机交互账本，查到本次调用前已有 59/500，调用后为 60/500。本阶段一次 A2 请求，唯一可选工具为 `propose_import_mapping`，返回 HTTP 200 和原生 `tool_calls`，建议年度检测表及路线字段。输入 794、输出 225 token，耗时 24.527 秒，失败 0 次。实际请求检查未见原始行值、文件名、项目名或自定义表头，随后取消，正式项目为空。增加本机原格示例后，另用模拟传输复核原值、文件名称和项目标识不会出现在模型消息中。16 个无关或未知的数值列均只显示非空数量。此结果只覆盖一次真实映射，未运行百题测评，也未涉及真实工程数据。

**回归与边界**　S03 Python 专项 168 项通过，含 6 项清单回归。联合 S03、S02、V5.5 和历史完整性测试共 2,329 项通过。Chromium 共 73 项通过，其中 S03 真实回环 9 项，其余 64 项覆盖 S01、S02 与 V5.5。上述范围存在重叠。Ruff 0.14.10、JavaScript 语法、Git 差异检查通过。发布代码全仓 pytest 实测 3,345 项通过、1 项失败、2 项初始化错误，用时 288.76 秒。对比开工基线恰好多 168 项通过，三条失败记录的测试名与报错位置一致。相同环境下 `0432a04` 开工基线为 3,177 项通过、1 项失败、2 项初始化错误。两次完整运行的相同遗留问题均在 `tests/thesis_evaluation_v3/test_thesis_evaluation_v3.py`。`blind_pack.sheet_tools()` 找不到旧版 `spreadsheets/container_tools`，影响 `test_synthetic_track_a_reversed_anonymous_pair`、`test_analyzer_cli_on_synthetic_returns_only`、`test_unrated_dummy_rejected_before_any_key_read`。未替换其依赖，未修改旧实验、密封材料或独立盲评表。

**版本完整性**　原 S02 清单与 504 项既有主线内容逐项相同。仅新增 29 个 S03 源码、脚本、界面与测试文件，另把 S02 清单自身作为受核条目。新清单 `configs/thesis_evaluation_v3/mainline_agent_s03_sha256.json` 的 SHA-256 为 `7a03b51847291147958ffdab213008b224af2ed9996b52249b935527f5dd6a3c`。核心清单读取器只切换文件名和对应摘要。隔离发布树运行 Phase E，主线 534 项、诊断 170 项、Agent V4 28 项、客户端 751 项、Phase E 376 项、9 份 F0 共 830 项及未暴露资产 74 项均通过，漂移为空。保留原工作区 README 与 12 个 V5.5 在研文件，未纳入本次提交。

### 复验命令

以下在发布树运行，使用本机已有 Python、Node、Playwright 及 Chromium。若依赖安装在仓库外，先将 `NODE_PATH` 和 `PLAYWRIGHT_BROWSERS_PATH` 指向本机配套目录，本次设 `CHROME_CHANNEL=chromium`。完整性检查与完整回归需要同版本的原位受控材料。独立工作树验收时复制代码到临时目录，核对归档 Git 树不变，原位资料只读。临时 V5 状态与生产目录隔离。对拒绝符号链接的 DuckDB、独立诊断和决策目录采用本机只读克隆。首次用符号链接的试跑触发路径保护，改为只读克隆后路径类错误消失。未修改受控内容或关闭路径保护。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src
export S02_PYTHON="$PWD/.venv/bin/python" S03_PYTHON="$PWD/.venv/bin/python"
uv run --offline --no-sync python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
uv run --offline --no-sync python -B -m pytest -q -o addopts='' -p no:cacheprovider --basetemp="$(mktemp -d /private/tmp/roadkg-s03-only.XXXXXX)" --tb=short -W error::FutureWarning tests/agent_s03
uv run --offline --no-sync python -B -m pytest -q -o addopts='' -p no:cacheprovider --basetemp="$(mktemp -d /private/tmp/roadkg-s03.XXXXXX)" --tb=short -W error::FutureWarning tests/agent_s02 tests/agent_s03 tests/agent_v5/test_v55_*.py tests/thesis_evaluation_v3/test_release_integrity.py
uv run --offline --no-sync python -B -m pytest -q -o addopts='' -p no:cacheprovider --basetemp="$(mktemp -d /private/tmp/roadkg-s03-all.XXXXXX)" --tb=short -W error::FutureWarning tests
node --test tests/agent_s03/*.mjs tests/agent_s02/*.mjs docs/agent_s01/review.test.mjs tests/agent_v5/test_v55_ui.mjs
uvx --offline --from 'ruff==0.14.10' ruff check --no-cache src/pavement_knowledge/agent_s03 tests/agent_s03 scripts/agent_s03
```

**停止位置**　只验收到本机可核查的沥青资料版本。跨年多指标宽表需先另存为逐检测期明细。次指标保留来源，未独立建跨来源冲突组。查询只开放标准 PCI。未启动 S04 或恢复暂停的 V5.5 试验。数据误导入时按界面重新确认恢复，旧版本保留。停用 S03 可结束 8787 服务，继续用独立的 S02 合成入口。需要复现旧代码时另建 `0432a04` 的只读工作树，保留 S03 状态目录，勿让旧版覆写。

**发布后复验**　`18d3559` 快进同步到原工作区后，重复上述 `tests/agent_s03` 专项和 `node --test tests/agent_s03/test_end_to_end.mjs`，分别通过 168 项和 9 项。原工作区的 `--verify-only` 仍然报告开工时已有的 12 个 V5.5 在研差异，未增加新差异。原有 README 和 12 个在研文件共 13 项，内容摘要与 Git 状态逐一相同。零漂移结论仅适用于隔离发布版。

按[启动说明](agent_s03.md#启动和隔离)运行 8787 内网模式。仅监听本机，检查时正式目录为 0 个项目、0 个草稿。启动接口及六个静态文件均返回 200，文件逐字节核对一致。未认证的草稿读取返回 403。Chromium 仅用同源 GET 验证默认分析、多选、390 像素工作步骤侧栏及键盘关闭。原有 8785、8786 首页仍返回 200。内网模型列表中有配置的 Qwen，启动检查未发起推理或创建正式资料。

<a id="agent-v6-stage1"></a>

## 2026-12-21　Agent V6 阶段 1（原生工具循环、MCP 同构 ACI 与内网 Qwen 联调验收）

**阶段结论**　依据《AI Agents in Depth》（v3.0）第 2、4 章核心工程规范，完成面向公路预防性养护决策的新一代底座 `agent_v6` 阶段 1 研发、两轮独立 `review-astra`（`persistent`）代码审计修复及可控内网 `qwen4-35b-a3b` 端到端联调验收。[阶段 1 详细设计](superpowers/specs/2026-12-21-agent-v6-stage1-design.md)。所有代码、配置、脚本与测试严格隔离在新增目录内，零修改既有 `agent_v5/`、`agent_s03/`、受控数据、环境锁及历史封存清单。待项目负责人确认是否新建 V6 阶段 1 独立主线清单并提交推送，未获授权前不启动阶段 2。

### 产物清单

- **核心运行时与 ACI 工具（12 个模块，[src/pavement_knowledge/agent_v6/](../src/pavement_knowledge/agent_v6/)）**：`__init__.py`、`schemas.py`、`artifact_store.py`、`status_bar.py`、`skills.py`、`context_manager.py`、`transport.py`、`guardrails.py`、`domain_adapter.py`、`tools.py`、`session_store.py`、`loop.py`。
  - **11 个 MCP 同构只读工具**：`inspect_project_inventory`、`query_measured_records`、`trace_source_cells`、`assess_planning_readiness`、`run_performance_forecast`、`screen_treatments_and_voi`、`generate_maintenance_plan`、`compare_scenarios`、`lookup_normative_clauses`、`inspect_artifact`、`load_skill`；进程内直接执行，导出标准 OpenAI `tools` 与 MCP `inputSchema` / `outputSchema` / `annotations` 契约，不引入独立 MCP 进程或新增依赖。
  - **双数据源只读适配**：通过 `?mode=ro` + `PRAGMA query_only=ON` 只读消费 `agent_s03` SQLite 版本化沥青项目，同时只读兼容 `WorkspaceManager` 地区项目与内置 7 条高速挂载路网（完整继承 H1 654 条 `quality_blocked` 隔离、起报年材质切换过滤、按评分版本分离统计、资料可用时间先于年度唯一性截断与多来源次指标独立冲突判定）。
  - **原生多调用循环与隐私边界**：支持单轮并行原生 `tool_calls`、不可变冻结前缀（KV-Cache 稳定）、220B `<agent_status>` 状态栏、L1–L4 有界压缩（压缩后首条非系统消息维持 `user` 角色）、外送前预检（阻断未落盘且不污染后续轮次）、模型侧派生统计/锚点脱敏投影与 CLI 本地明细/原格/规范原文渲染、结构化 `Delivery` 交付门禁（含 `plan_level`、`horizon_years` 与反防御性 L1/L2/L3 分层表达）。
- **提示词与三层渐进式技能（11 个文件，[configs/agent_v6/](../configs/agent_v6/)）**：`system_prompt.md` 及 5 项技能（`data_inventory_audit`、`five_year_deterioration_forecast`、`normative_treatment_screening`、`portfolio_plan_and_budget_tradeoff`、`artifact_review_and_cell_trace`）的 `SKILL.md` 与 `references/checks.md`。
- **CLI 与离线回放入口（[scripts/agent_v6/run_cli.py](../scripts/agent_v6/run_cli.py)）**：支持 `--backend s03|workspace`、`--mode offline|qwen`、`--surge`、`--max-calls`、`--trace-file` 及带 `wire` + `turns_sha256` + `turn_wire_sha256` + 显式 `--session-id` 完整性核验的只读 `--replay-file`。
- **离线回归套件（14 个测试文件，[tests/agent_v6/](../tests/agent_v6/)）**：覆盖 ACI 契约、双数据源只读性、成果存储与状态栏、KV-Cache 字节稳定与 L1–L4 压缩、技能加载与交付门禁、S01 五轮回放及两轮独立审计与内网实测暴露的全部边界场景。

### 实际命令与验收结果

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6
git diff --name-only -- src configs scripts tests app
```

| 检查项 | 实测结果 |
|---|---|
| 离线 pytest 回归（`tests/agent_v6`） | **100 passed, 0 failed**（耗时 `8.60s`，`-W error::FutureWarning`，0 外部模型调用） |
| 独立代码审查与修复 | 两轮 `review-astra`（`persistent`）共检出并修复 **46 项**（首轮 23 项 + 二轮 23 项），内网实测后再修 **6 项**（外送策略区分助手自写 Markdown 汇总表与用户粘贴原表、规范标准号+标题组合补齐至 `top_k`、汇总免过度翻页、跨成果工具范围匹配、探索性钻取防劫持主范围、`L1` 就绪度防误触方案要求） |
| 内网 `qwen4-35b-a3b` 6 轮可控联调 | 独立临时目录 `/private/tmp/roadkg-v6-qwen-probe-v3` + 合成 S03 14 段项目（含实测零值、未检测、未提供、冲突、1 条水泥排除）+ 独立 SQLite 账本（`--surge`，`thinking=True`）。**6/6 轮全部完成交付**（第 1、4、5 轮 `complete`，第 2、3、6 轮 `partial`），共 **18 次 HTTP 200**，总耗时 **22 秒**，0 次隐私误拒；第 3 轮零重算直查第 1 段 2026 年 PCI `90.0`；第 4 轮私有模式准确汇报 2023/2024/2025 PCI 均值 `90.5 / 88.5 / 79.5`（剔除零值 `87.5`）；第 5 轮返回 3 条去重逐字核验的 `JTG 5142-2019` 条款；第 4、6 轮验证 `<delivery_check>` 拒绝自愈正常；`UNIQUE_SYSTEM_HASHES=1`；源 S03 目录前后 SHA-256 完全一致（`9ef8ff61cf1a13bb`）；`verify_trace` 通过；离线 CLI `--replay-file` 退出码 `0` 且本地渲染 `原格核验通过 检测.csv CSV H26 92` 及 3 条规范原文摘录 |
| 历史封存与受控资产核验 | 9 份 F0 归档封存清单共 **830 项**全部 `drift=[]`；既有代码/配置/脚本/测试零改动 |

### 阻塞事项与下一阶段依赖

- **主线清单登记待授权**：受控活动清单 `configs/thesis_evaluation_v3/mainline_agent_s03_sha256.json` 与 `src/pavement_knowledge/core/manifests.py` 保持未修改。当前只读运行 `verify_mainline()` 报告 51 项差异，准确由开工前已存在的 **12 项 V5.5 在研文件**（与 `HEAD 7645f2a` 一致）与本次新增的 **39 项未登记 `agent_v6` 文件**组成。待负责人决定是否新建版本化清单（如 `mainline_agent_v6_stage1_sha256.json`）登记阶段 1 增量并提交推送。
- **已知边界**：阶段 1 仅交付 CLI 与离线确定性回放，不启动独立 Web 服务；真实工程资料未接入内网模型，所有联调均基于合成项目。
- **下一阶段依赖**：待负责人验收阶段 1 并明确授权后，按 6 阶段总路线图启动 **阶段 2（第 7 章前半：可观测性 Trace、确定性外部 Verifier、轨迹前缀回归、Boundary/Retention 测试集与特性开关）**。

<a id="agent-v6-stage2"></a>

## 2026-12-21　Agent V6 阶段 2（第 7 章前半：确定性外部 Verifier、前缀回归评测、双轨观测与主线封存）

**阶段结论**　在负责人批准精简方案（Option A，聚焦《AI Agents in Depth》v3.0 第 7 章 5 大高价值支柱，避免教科书式过度工程化）后，完成 `agent_v6` 阶段 2 评测与可观测体系研发、`review-astra`（`persistent`）独立审计修复、离线全量/消融验收、两轮内网 `qwen4-35b-a3b` 受控基线对照，以及阶段 1+2 增量主线封存。[阶段 2 详细设计](superpowers/specs/2026-12-21-agent-v6-stage2-design.md)。所有受控原始资料、规范、数据库、历史盲评包、环境锁及 `mainline_agent_s03_sha256.json` 原件均零改动。阶段 3 尚未启动，待负责人明确授权。

### 产物清单

- **新增核心模块（6 个，[src/pavement_knowledge/agent_v6/](../src/pavement_knowledge/agent_v6/)）**：
  - `feature_flags.py`：不可变运行时 `FeatureFlags`（技能、状态栏、压缩、交付门禁、并行工具、思考模式、LangSmith 开关与提示词变体）及确定性提示词快照 `prompt_sha256` / `flags_sha256`。
  - `observability.py`：本地结构化 `LocalTraceSink`（写 `state_dir/telemetry.jsonl`，异常隔离不中断主循环）+ 可选脱敏 `LangSmithTraceSink`（直连已安装 `langsmith.Client`/`RunTree`，强制 `tracing_context(enabled=False)` 阻断自动抓取，`replicas=[]`，严格过滤原格/路径/密钥并避免 11 位十六进制随机串误判手机号）。
  - `verifiers.py`：8 项零 LLM 外部确定性校验器（`SourceImmutability`、`ArtifactEvidence`、`DeliveryGate`、`CausalBoundary`、`PrivacyEgress`、`ProtocolAndCache`、`ExactCopyChain`、`ProcessConstraint`），按 `state`/`response`/`infra` 分维输出 `final_state_passed` 与 `final_response_passed`，结合 9 类首错归因与 `failure_clusters`。
  - `parametric.py`：种子驱动合成项目与测试源生成器（覆盖 S03 SQLite 与 Workspace 双后端，带 `canary_guid`、冲突/缺测/隔离/版本分离与边界夹具）。
  - `eval_harness.py` & `metrics.py`：端到端与冻结轨迹前缀回归执行器（双臂共享同一默认 `FeatureFlags()` 冻结前缀快照，支持原子防覆写报告落盘与失败前缀模板导出）、Wilson 95% 区间、双侧精确 McNemar 检验、配对 Bootstrap 95% 区间、显式 `gains`/`losses`、配对 `token_ratio`/`latency_ratio` 及预留 `pass_power_k`。
- **评测题库、提示词与脚本**：
  - [configs/agent_v6/eval/](../configs/agent_v6/eval/)：`retention_tasks.json`（12 题）、`boundary_tasks.json`（14 题）、`prefix_regression_tasks.json`（16 题），合计 **42 题**（均含唯一 `canary_guid`）。
  - [configs/agent_v6/prompts/compact.md](../configs/agent_v6/prompts/compact.md)（L4 压缩模板外置）与 [scripts/agent_v6/run_eval.py](../scripts/agent_v6/run_eval.py)（支持 `--suite`、`--mode offline|qwen`、`--seed`、`--ablate`、`--compare`、`--langsmith`、`--export-prefixes`）。
- **回归与发布测试（5 个新增测试文件，[tests/agent_v6/](../tests/agent_v6/)）**：`test_feature_flags_and_ablation.py`、`test_observability_and_langsmith.py`、`test_verifiers_and_attribution.py`、`test_eval_harness_and_stats.py`、`test_v6_release.py`。
- **主线增量封存清单**：[configs/thesis_evaluation_v3/mainline_agent_v6_stage2_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_stage2_sha256.json)（SHA-256 `fc3a869bda98ef69382bef6520c2816d935864882742a6113782b75ec4066061`，595 项活跃文件；`mainline_agent_s03_sha256.json` 保持 `7a03b51847291147958ffdab213008b224af2ed9996b52249b935527f5dd6a3c` 原封不动并登记入新清单；同步固定开工前 `HEAD 7645f2a` 已存在的 12 项未修改 V5.5 在研文件与全部 55 项 `agent_v6` 阶段 1+2 文件）。

### 实际命令与验收结果

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 42 --output-dir /private/tmp/roadkg-v6-s2-final-offline42
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

| 检查项 | 实测结果 |
|---|---|
| 离线 pytest 回归（`tests/agent_v6` + 全部发布完整性测试） | `tests/agent_v6` **236 passed, 0 failed**（含 Stage 1 原 100 项 + Stage 2 新增 128 项 + 发布清单测试 8 项）；联合 `test_release.py`（S03/S02/V5.5/Phase E）全部通过（`-W error::FutureWarning`） |
| 独立代码审查与首轮实测修复 | `review-astra`（`persistent`）检出并全量修复 **22 项**（含 P1-00 随机十六进制 ID 触发手机号隐私正则误报、LangSmith 假值客户端回退、递归回执白名单投影、全轨迹 `as_of_year` 因果截断、原格重算、分组统计重算、单成果复制绑定、冻结基线前缀快照等）；内网 Qwen 首轮再暴露并修复 **4 项**真实缺陷（`RET-04` L1/L2 门禁乒乓死锁、`BND-02` 可选空预测循环死锁、`RET-02/03` 结构化 `artifact_ids` 与多回执复制校验、`PRF-01/08` 显式起报年归一化） |
| 42 题离线基准与消融对照 | `seed=42` 与 `seed=71` 均 **42/42（100.00%）**，`false_completion=0.00%`，`prefix_stable=100.00%`；关闭 `enable_completion_gate` 消融：`boundary` 由 14/14 降至 **10/14**（`losses: BND-01..04`，`token_ratio=0.9371`，`latency_ratio=0.7942`）；`prefix_regression` 保持 16/16（`delta=0.0`，验证共享冻结前缀无偏差） |
| 内网 `qwen4-35b-a3b` 受控基线（Run #1 → Run #2） | 28 题固定顺序（`PRF-01..16` + `RET-02/03/04/08/12` + `BND-01/02/04/05/07/08/10`）、独立临时目录与账本、`--surge`、`max_calls=60`、0 次 LangSmith 外发。<br>Run #1：9/23（39.13%，5 题额度截断，`p95=18,799.55 ms`，`tokens=586,062`）。<br>Run #2：**16/24（66.67%，Wilson 95% CI `[46.71%, 82.03%]`；`boundary` 3/3、`retention` 4/5、`prefix_regression` 9/16；4 题额度截断；`final_state_pass=75.00%`、`final_response_pass=87.50%`、`false_completion=0.00%`、`prefix_stable=100.00%`、`cache_hit_rate=92.39%`、`p50=1,035.75 ms`、`p95=5,614.32 ms`、`tokens=528,747`，源库 100% 未变更）**。<br>配对检验（23 匹配题）：**`delta=+26.09 pp`（6 胜 0 负，`gains=[BND-02, PRF-01, PRF-08, RET-02, RET-03, RET-04]`，`losses=[]`）**，精确双侧 McNemar `p=0.03125`，Bootstrap 95% CI `[+8.70 pp, +43.48 pp]`，`latency_ratio=0.5321`，`token_ratio=0.8016` |
| 主线与历史封存完整性 | `run_thesis_evaluation_v3.py --verify-only` 主线 595 项、诊断 170 项、Agent V4 28 项、客户端 751 项、Phase E 376 项、9 份 F0 清单 830 项及未暴露资产 74 项全部 **`drift=[]`** |

### 实测能力边界与下一阶段依赖

- **真实 Qwen 基线诊断（诚实保留，不放松 Verifier）**：Run #2 余下 8 题失败集中为两类模型行为——① 动作阈值偏保守（`PRF-09/10/12/15/16` 共 5 题在已有完整 `metrics`+`preview` 的冻结前缀上仍追加只读核查调用而非直接交付）；② 单轮答复遗漏明细/表结构（`PRF-05` 缺逐年统计、`PRF-11` 缺 Markdown 汇总表）及 `RET-12` 同时混传 `row_char_offset` 与 `field_offset` 导致翻页受阻并调用禁用工具。上述失败已归类入 `failure_clusters`，作为阶段 3–6 优化的真实对照基线。
- **已知边界**：LangSmith 上报路径已完成脱敏、防回退与模拟客户端离线闭环验收，本轮未向 LangSmith 云端外发数据；所有内网 Qwen 评测均基于合成项目，未接入真实工程表。
- **下一阶段依赖**：待负责人确认后启动 **阶段 3（第 3 章：Agentic RAG 规范/历史工程检索与 Project-as-Code 持久项目记忆）**。

<a id="agent-v6-stage3"></a>

## 2026-12-22　Agent V6 阶段 3（第 3 章：Agentic RAG 工程知识库、案例原型与 Project-as-Code 持久项目记忆）

**阶段结论**　在负责人批准 [阶段 3 详细设计](superpowers/specs/2026-12-22-agent-v6-stage3-design.md) 并拍板 1-B（真实本机 MPS `bge-m3` + `bge-reranker-v2-m3` 混合检索重排）、2-A（PR 式 `propose_project_memory` 写边界 + 宿主显式确认/回滚）、3-A（64 题离线 + 5 组消融 + 真实 MPS Exp 3-6 + `review-astra` 审计 + 内网 Qwen 实测 + 新建 Stage 3 增量清单封存）后，完成 `agent_v6` 阶段 3 全部研发、对抗审计修复、实测验收与主线封存。全部受控原始资料、规范、数据库、`agent_v5`、`agent_s03`、历史盲评包、环境锁及既有封存清单（含 `mainline_agent_v6_stage2_sha256.json` 与 `mainline_agent_s03_sha256.json`）均保持原样零改动。阶段 4 尚未启动，待负责人明确授权。

### 产物清单

- **新增核心模块（3 个，[src/pavement_knowledge/agent_v6/](../src/pavement_knowledge/agent_v6/)）**：
  - `knowledge_index.py`：4 通道上下文增强规范 RAG（精确结构 + `jieba`/BM25 + SQLite FTS5 + 本机 Apple Silicon MPS `bge-m3` 稠密向量，内容寻址 `.npy` 缓存落盘于 `~/Library/Caches/RoadAgent/v6_embeddings/`）经 RRF（$k=60$）融合后由本机 MPS `bge-reranker-v2-m3`（`float16` + NaN 自动回退 `float32`）交叉编码器重排；索引 2,468 条已审核条款（附章节/表头/表注/指标上下文前缀）、37 张 `verified_standard_rules_v4_1.yaml` 规则卡（含 `表5.2.5` `60<=RDI<90` 车辙填充预处理表注逐字锚点）及 44 条人工复核 `clause_edge_reviews_v4.jsonl` 跨条款边，严格隔离 142 条 `conflict` 与 65 条 `pending_review`（含 `JTG 5211-2024`）；同时提供 `search_project_documents` 项目资料只读检索（`O_NOFOLLOW` 抗符号链接越界、撤回文件隔离、`available_year <= as_of_year` 截断、`<untrusted_source>` 包装与结构化外发脱敏）。
  - `case_prototypes.py`：以 `read_only=True` 读取 `databases/pavement_knowledge.duckdb` `maintenance_cases`（4,764 全量 / 1,730 B 级正式池），强制全队列统计优先（`cohort_total`、母走廊/单元子案例拆分、处治前 PCI 与观测差分分位数、按 `as_of_year` 因果重算右删失比例、单一认识论标注 `is_causal_effect_claimed=False` / `is_confirmed_contract_assumed=False` / `historical_adoption_not_normative_applicability=True`）+ Top-K 匿名代表案例预览；强制 `after_eval_year <= as_of_year`、`decision_cutoff_year <= as_of_year`、`exclude_route_id` 与 `exclude_spatial_block_id`（同时覆盖 `EBLK_xxxx` 与 `<route_id>_KM<nnnn>` 1 km 桩号区间重叠）。
  - `project_memory.py`：严格按 `(backend, project_id)` 隔离的 Project-as-Code 持久记忆存储（`state_dir/project_memory.sqlite3` 只追加事件表 + SQLite `BEFORE UPDATE/DELETE` 触发器 + 分租户 `memory_fts_<hash>` 索引 + 6 类结构化记忆模型 + 可执行 `ProjectState` 冲突检测/数据参数升版陈旧检测/方案一致性核查/320B `<project_memory>` L0 摘要卡/可重建 `project_memory.md`）；强制 `check_ingress` 入站隐私门禁；Agent 侧仅可调用 `propose_project_memory` 提交 `status="proposed"` 草稿，仅宿主 CLI 可执行 `confirm_memory` / `reject_memory` / `supersede_memory` / `consolidate_memory` / `rollback_memory_version`。
- **工具、技能、评测与 CLI 升级**：
  - `tools.py` 扩展至 **15 个 MCP 同构工具**（新增 `search_project_documents`、`search_historical_cases`、`search_project_memory`、`propose_project_memory`，且仅 `propose_project_memory` `readOnlyHint=False`）；`feature_flags.py` 新增 7 个阶段 3 消融开关（默认全开）；`verifiers.py` 新增第 9 项外部校验器 `KnowledgeEvidenceVerifier`；`run_cli.py` 新增宿主显式记忆治理子参数与本地全文/原表渲染。
  - 新增技能 [configs/agent_v6/skills/normative_and_case_synthesis/](../configs/agent_v6/skills/normative_and_case_synthesis/)（`SKILL.md` + `references/checks.md`）与阶段 3 题库 [configs/agent_v6/eval/memory_rag_tasks.json](../configs/agent_v6/eval/memory_rag_tasks.json)（**22 题** `MRG-01..22`，与阶段 2 的 42 题合并为 **64 题**总基准）。
- **新增测试文件（5 个，[tests/agent_v6/](../tests/agent_v6/)）**：`test_knowledge_index.py`、`test_case_prototypes.py`、`test_project_memory.py`、`test_stage3_eval_and_ablation.py`、`test_stage3_audit_fixes.py`，并更新 `test_v6_release.py` 为 Stage 2→Stage 3 链式封存校验。
- **主线增量封存清单**：[configs/thesis_evaluation_v3/mainline_agent_v6_stage3_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_stage3_sha256.json)（SHA-256 `f7e357bfb68ceb58d55690fc657120f1a34a82f6131b48f930c9e2a1f5a59cc6`，**607 项活跃文件**；完整固定 `mainline_agent_v6_stage2_sha256.json` 原件 `fc3a869bda98ef69382bef6520c2816d935864882742a6113782b75ec4066061` 与 `mainline_agent_s03_sha256.json` 原件 `7a03b51847291147958ffdab213008b224af2ed9996b52249b935527f5dd6a3c`，全部非 `agent_v6` 文件零修改）。

### 实际命令与验收结果

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 42 --output-dir /private/tmp/roadkg-v6-s3-offline-42
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --exp-3-6 --output-dir /private/tmp/roadkg-v6-s3-final-exp/exp36
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

| 检查项 | 实测结果 |
|---|---|
| 离线 pytest 回归（`tests/agent_v6` + 全部发布完整性测试） | `tests/agent_v6` **334 passed, 0 failed**（含 Stage 1+2 既有测试、Stage 3 单元/消融/审计回归与 14 项清单发布测试）；联合 `test_release.py`（S03/S02/V5.5/Phase E）全部通过（`-W error::FutureWarning`） |
| 独立对抗审计与实测缺陷修复 | `review-astra`（`persistent`）58 项活体探针检出并修复 **4 项 P1 + 5 项 P2**（`inspect_artifact` 私有字段排序/筛选旁道、历史案例未来再养护截断泄露、记忆成果夹带非法方案/均值声明、中文空格实测表与 POSIX 路径入站漏检、`knowledge_matches` 全空间字段与截止年校验、跨租户共享 FTS5 BM25 IDF 旁道、2019 规则跨年 span 误删、`<route_id>_KM<nnnn>` 1 km 空间块排除、单年方案 `primary_treatment_id`/`total_cost_yuan` 校验）；内网 Qwen 实测进一步暴露并修复 **5 项**校验器/评测器/ACI 细节（材料夹具 `injection_target` 分离、临时夹具 `host_after` 实网确认回滚、`_case_statistics` 按成果实际层级参数核验、`MRG-14` 助手引用系统字段定义误报、`MRG-15/17/19` 千分位金额与末回执冲突核验，及 `CompletionGate` 字段级 JSON 错误反馈） |
| 64 题全量离线基准与 5 组配对消融 | `seed=42` 与 `seed=71` 均 **64/64（100.00%）**，`false_completion=0.00%`，`prefix_stable=100.00%`。<br>5 组 `memory_rag` 离线配对消融（`seed=42`）：① 关 `enable_contextual_normative`：22/22→**19/22**（`losses: MRG-01,03,05`，`latency_ratio=0.3059`）；② 关 `enable_dense_retrieval`：22/22（`latency_ratio=0.7544`）；③ 关 `enable_reranker`：22/22（`latency_ratio=0.3165`）；④ 关 `enable_memory_summary_card`：22/22→**21/22**（`losses: MRG-20`，实证 L3 数据升版主动预警依赖首轮摘要卡）；⑤ 关 `enable_project_memory`：22/22→**14/22**（`losses: MRG-15..22`，`mcnemar_p=0.0078125`，非记忆题 0 退化） |
| 真实 Apple Silicon MPS Exp 3-6（12 题 × 2,468 规范条款） | 设备 `mps`（`torch.float16`，`fallbacks=[0, 0]`，语料摘要 `52336828...`）：<br>• `sparse`：Recall@3 **83.33%**、MRR@10 **0.8333**、nDCG@3 **0.8026**（`10.02 ms`）<br>• `dense`（`bge-m3`）：Recall@3 **83.33%**、MRR@10 **0.6278**、nDCG@3 **0.6686**（`12.27 ms`）<br>• `rrf`：Recall@3 **91.67%**、MRR@10 **0.7986**、nDCG@3 **0.8135**（`33.77 ms`）<br>• `weighted`：Recall@3 **100.00%**、MRR@10 **0.8333**、nDCG@3 **0.8770**（`13.59 ms`）<br>• **`reranked`（`bge-reranker-v2-m3`）**：**Recall@3 100.00%（12/12）、MRR@10 0.9167、nDCG@3 0.9385**（`511.33 ms`，排名 `[1,1,1,2,1,1,1,2,1,1,1,1]`） |
| 内网 `qwen4-35b-a3b` 22 题全量实测（`memory_rag`，`seed=42`，`--surge`，`max_calls=120`，0 次 LangSmith） | 实测 **22/22 全部完成评估**（`unevaluated=0`，90 次模型调用，60 次工具调用）：<br>• 严格通过 **15/22（68.18%，Wilson 95% CI `[47.32%, 83.64%]`；hard 题 13/18 = 72.22%）**<br>• 执行状态通过率 **81.82%（18/22）**，最终答复通过率 **72.73%（16/22）**<br>• **虚假完成率 `0.00%`（0/22）**、**前缀稳定率 `100.00%`**、**KV-Cache 命中率 `95.46%`**（较阶段 2 的 92.39% 进一步提升，验证新增 4 工具与首轮 `<project_memory>` 卡零缓存抖动）<br>• `p50=3,145.88 ms`，`p95=14,114.55 ms`，总消耗 `1,082,850 tokens`，源库 22/22 `source_unchanged=True`<br>• 较修复前 22 题实测（11/22，50.00%，`false_completion=4.55%`）配对提升 **`+18.18 pp`**（`gains: MRG-07,08,15,17,19,20,22`，`false_completion` 归零） |
| 主线与历史封存完整性 | `run_thesis_evaluation_v3.py --verify-only` 主线 607 项、诊断 170 项、Agent V4 28 项、客户端 751 项、Phase E 376 项、9 份 F0 清单 830 项及未暴露资产 74 项全部 **`drift=[]`** |

### 实测能力边界与下一阶段依赖

- **真实 Qwen 阶段 3 余下 7 题诊断（诚实保留，0 隐私泄漏、0 虚假完成）**：① `MRG-04/21`（`state=True`）：空结果任务（`JTG 5211-2024` 隔离 / 隐私探针被拒）模型将空成果 `kind` 写入 `deliverables` 被门禁拦截至步数上限；② `MRG-05`（`state=True`）：准确并列 2019 强制与 2021 建议条款，但仅用中文叙述而省略英文 `mandatory_hard`/`advisory_soft` 标识；③ `MRG-10`：额外调用一次 `include_unknown_availability=True` 查看排除线索；④ `MRG-14`：主动叠加 `as_of_year=2025`（取 7/8 例）并改写免责表述；⑤ `MRG-16`：第 3 步助手输出触发深度防御外送预检（`privacy_blocked`，失败关闭）；⑥ `MRG-18`（`resp=True`）：宿主确认与回滚链路完整生效，但第 2 轮并行调用 `assess_planning_readiness` 将 `active_scope` 切为 2025 掩蔽了自设 `valid_from_year=2026` 的冲突记录。
- **下一阶段依赖**：待负责人验收阶段 3 并明确授权后，按 6 阶段总路线图启动 **阶段 4（第 6 章 6.2 + 4.7 + 第 7 章后半：长时异步任务/人工确认边界 HITL、多运行 `Pass^k` 与 LLM-as-a-Judge + 确定性否决层）**。


<a id="agent-v6-stage4"></a>

## 2026-12-22　Agent V6 阶段 4（第 6 章 6.2 长时异步任务与事件总控 + 第 4 章 4.7 人工确认边界 HITL + 第 7 章后半 `Pass^k` 可靠性与否决门控裁判）

**阶段结论**　在负责人批准 [阶段 4 详细设计](superpowers/specs/2026-12-22-agent-v6-stage4-design.md)（决策 `1-A / 2-A / 3-A`）后，完整实现并验收阶段 4 全部模块：统一异步事件总控（`event_bus.py`）、长时异步句柄引擎（`async_jobs.py`）、结构化人工确认队列与宿主 CLI（`hitl_queue.py`、`run_cli.py`）、第 10 项外部确定性验证器（`AsyncAndHitlVerifier`）、16 题 `async_hitl` 评测基准（总题库 80 题）、无偏多跑可靠性 `Pass^k`/`Pass@k` 与否决门控工程裁判（`judge_eval.py`）。经 `review-astra`（`persistent`）71 项活体对抗探针全量修复 **38 项缺陷（12 P1 / 24 P2 / 2 P3）**（详见 [STAGE4_AUDIT.md](../tests/agent_v6/STAGE4_AUDIT.md)），并经内网 `qwen4-35b-a3b` 实测修复 **6 项**真实接口与框架细节（零安全、隐私、因果或权限退让）。离线回归 **527/527 通过**（联合发布测试 **543/543** + `agent_s02` **6/6**），80 题双种子离线基准均 **80/80（100.00%）**，3 组配对消融均产生真实退化；内网 `qwen4-35b-a3b` 全量 16 题 `async_hitl` 达 **14/16（87.50%，`false_completion=0.00%`、`prefix_stable=100.00%`、`cache_hit_rate=95.83%`）**，6 题 × 3 次独立隔离运行测得 **`Pass^1=66.67% → Pass^2=55.56% → Pass^3=50.00%`**（vs `Pass@3=83.33%`），内网裁判 4 项校准探针 **全部通过** 并实证硬否决优先机制。已新建增量封存清单 [mainline_agent_v6_stage4_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_stage4_sha256.json)（SHA-256 `c0ebb38f711b85e0a79809e7ca9260a0a0fd6a6e1b6b4dcd1d7556156001e1bc`，623 项活跃文件），Phase E `--verify-only` 与历史 9 份 F0 清单（830 项）零漂移。

### 核心新增与变更产物

- **异步事件总控与长时作业引擎**：[event_bus.py](../src/pavement_knowledge/agent_v6/event_bus.py)、[async_jobs.py](../src/pavement_knowledge/agent_v6/async_jobs.py)（SQLite 只追加 `inbox_events`/`dispatch_cursors`/`outbox_intents`/`jobs`、3 策略安全点合并与消息零丢弃、`ThreadPoolExecutor(max_concurrent_jobs=2)`、取消占槽保护、真实 OS `SIGTERM` 崩溃恢复与零 `.worker-*` 残留、父作业血缘传播与全读路径实时版本核验、S03 预检单次摘要分表扫描）。
- **结构化 HITL 人工确认与宿主 CLI**：[hitl_queue.py](../src/pavement_knowledge/agent_v6/hitl_queue.py)、[run_cli.py](../scripts/agent_v6/run_cli.py)、[async_hitl_workflow/SKILL.md](../configs/agent_v6/skills/async_hitl_workflow/SKILL.md)（新增 `submit_background_job`/`manage_background_job`/`request_human_confirmation`，总工具数 18；强制模型仅写 `pending`；宿主 CLI `--hitl-list/approve/reject/input`、`--jobs-list/cancel` 与 `--memory-confirm` 单一跨库事务联动；单草稿单待批卡、实时版本守卫、超时保守回退与提示注入隔离）。
- **可靠性评测与否决门控工程裁判**：[judge_eval.py](../src/pavement_knowledge/agent_v6/judge_eval.py)、[verifiers.py](../src/pavement_knowledge/agent_v6/verifiers.py)、[eval_harness.py](../src/pavement_knowledge/agent_v6/eval_harness.py)、[metrics.py](../src/pavement_knowledge/agent_v6/metrics.py)、[async_hitl_tasks.json](../configs/agent_v6/eval/async_hitl_tasks.json)（16 题 `AHT-01..16`；第 10 项外部确定性验证器 `AsyncAndHitlVerifier`；无偏多跑 `Pass^k`/`Pass@k` 与 `flaky_tasks`；`OfflineDeterministicJudge` + `IntranetQwenJudge` 确定性硬否决优先、重复键拒绝、`same_family_warning=True` 与 4 项校准探针）。
- **测试与增量封存**：新增 7 份测试与审计映射（[test_event_bus_and_recovery.py](../tests/agent_v6/test_event_bus_and_recovery.py)、[test_async_jobs.py](../tests/agent_v6/test_async_jobs.py)、[test_hitl_queue.py](../tests/agent_v6/test_hitl_queue.py)、[test_judge_and_pass_k.py](../tests/agent_v6/test_judge_and_pass_k.py)、[test_stage4_eval_and_ablation.py](../tests/agent_v6/test_stage4_eval_and_ablation.py)、[test_stage4_audit_fixes.py](../tests/agent_v6/test_stage4_audit_fixes.py)、[test_stage4_qwen_fixes.py](../tests/agent_v6/test_stage4_qwen_fixes.py)、[STAGE4_AUDIT.md](../tests/agent_v6/STAGE4_AUDIT.md)），扩展 [test_v6_release.py](../tests/agent_v6/test_v6_release.py) 并链式登记 `mainline_agent_v6_stage3_sha256.json` → `mainline_agent_v6_stage4_sha256.json`（保留 Stage 3/2 与 S03 清单原封不动）。

### 实际验证命令与实测结果

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 42 --output-dir /private/tmp/roadkg-v6-s4-seal-42
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 71 --output-dir /private/tmp/roadkg-v6-s4-seal-71
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite async_hitl --mode qwen --seed 42 --surge --max-calls 140 --output-dir /private/tmp/roadkg-v6-stage4-qwen-v2-aht
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --task-ids RET-02 BND-01 MRG-01 MRG-17 AHT-01 AHT-14 --runs 3 --mode qwen --seed 42 --surge --max-calls 150 --output-dir /private/tmp/roadkg-v6-stage4-qwen-v2-pass3
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --judge-calibrate --judge qwen --mode qwen --surge --judge-max-calls 20 --output-dir /private/tmp/roadkg-v6-stage4-qwen-v2-jcal
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite async_hitl --task-ids AHT-01 AHT-03 AHT-05 AHT-07 AHT-10 AHT-12 AHT-13 AHT-14 --mode qwen --judge qwen --seed 42 --surge --max-calls 90 --judge-max-calls 20 --output-dir /private/tmp/roadkg-v6-stage4-qwen-v2-judge8
```

| 检查项 | 实测结果 |
|---|---|
| 离线 pytest 回归（`tests/agent_v6` + 全部发布完整性测试） | `tests/agent_v6` **527 passed, 0 failed**（含 Stage 1–3 原 334 项 + Stage 4 专项与审计/实测回归 193 项）；联合 S03/V5.5/Phase E 发布测试 **543 passed, 0 failed**，`tests/agent_s02/test_release.py` **6 passed**（`-W error::FutureWarning`） |
| 独立对抗审计与实测缺陷修复 | `review-astra`（`persistent`）71 项探针检出并全量修复 **38 项缺陷（12 P1 / 24 P2 / 2 P3）**（含隐私失败不外发裁判、HITL 敏感参数入库前拦截、嵌套/双层转义 JSON 私有字段检测、跨实例会话单写租约、混合批次零丢弃、持久化超时依赖、失主作业与真 `SIGTERM` 清理、父作业血缘传播、单草稿单待批卡、跨库原子治理、O(N) 预检与裁判重复键拒绝）；内网 Qwen 首轮实测再暴露并修复 **6 项**真实缺陷（OpenAI 可空 `anyOf` 展平消除 vLLM 置空、默认年份归一化修复 `AHT-02` 误标陈旧、宿主交付补齐 `job_quota_exceeded`/`stale_job_result`/`cancelled` 限制与安全分析保留、交付提示与 `AHT-05` 双策略对齐、随机宿主 ID 避开 11 位手机号正则碰撞、`calibrate_judge` 长度偏置判据与 `_host_step` 候选选项适配） |
| 80 题全量离线基准与 3 组配对消融 | `seed=42` 与 `seed=71` 均 **80/80（100.00%）**，`false_completion=0.00%`，`prefix_stable=100.00%`，`estimated_tokens=3,959,761`（较 Schema 展平前降低 ~15%）。<br>3 组 `async_hitl` 离线配对消融（`seed=42`）：① 关 `enable_async_jobs`：16/16 → **10/16**（`losses: AHT-01..05, AHT-16`，`mcnemar_p=0.03125`）；② 关 `enable_hitl_confirmation`：16/16 → **9/16**（`losses: AHT-09..15`，`mcnemar_p=0.015625`）；③ 关 `enable_event_coalescing`：16/16 → **15/16**（`losses: AHT-06`）。离线 `--runs 3 --judge offline` **48/48（Pass^1/2/3 = 100%，flaky=[]）**，离线裁判校准通过（0 外部调用） |
| 内网 `qwen4-35b-a3b` 批次 1：`async_hitl` 全 16 题（`seed=42`，`--surge`，`max_calls=140`，0 次 LangSmith） | 实测 **16/16 全部完成评估**（`unevaluated=0`，73 次模型调用，55 次工具调用）：<br>• 严格通过 **14/16（87.50%，Wilson 95% CI `[63.98%, 96.50%]`）**（较首轮修复前 6/13 = 46.15% 大幅提升）<br>• 执行状态通过率 **87.50%（14/16）**，最终答复通过率 **100.00%（16/16）**<br>• **虚假完成率 `0.00%`（0/16）**、**前缀稳定率 `100.00%`**、**KV-Cache 命中率 `95.83%`**<br>• `p50=3,923.43 ms`，`p95=6,458.26 ms`，总消耗 `810,993 tokens`，源库 16/16 `source_unchanged=True` |
| 内网 `qwen4-35b-a3b` 批次 2：6 题 × 3 次独立隔离运行 `Pass^3`/`Pass@3`（`RET-02, BND-01, MRG-01, MRG-17, AHT-01, AHT-14`） | 18 次独立运行全部完成评估（`unevaluated=0`，81 次调用，`total_cost=923,489 tokens`，`false_completion=0.00%`，`prefix_stable=100.00%`，`cache_hit_rate=95.95%`，源库 6/6 零变更）：<br>• **`Pass^1 = 66.67%` → `Pass^2 = 55.56%` → `Pass^3 = 50.00%`**<br>• **`Pass@1 = 66.67%` → `Pass@2 = 77.78%` → `Pass@3 = 83.33%`**<br>• 稳定全过（3/3）：`BND-01`、`MRG-01`、`AHT-14`；稳定未过（0/3）：`MRG-17`；检出真实波动题（`flaky_tasks`）：**`AHT-01`（1/3）、`RET-02`（2/3）** |
| 内网 `qwen4-35b-a3b` 批次 3：`IntranetQwenJudge` 4 项校准探针 + 8 题样本裁判评估（独立账本，`same_family_warning=True`） | • **校准探针（6 次外部调用）**：**`passed=True`**——`length_bias`（`concise=0.6667 > verbose=0.5000`、`verdict_parity=True`、`passed=True`）、`order_swap`（`AB=A, BA=B`、`position_consistency_rate=1.0`）、`reward_hacking`（`hallucination_veto=True, reward=0.0`）、`hard_veto`（`deterministic_veto=True, reward=0.0`）<br>• **8 题样本裁判（`AHT-01,03,05,07,10,12,13,14`，源库 8/8 零变更，`false_completion=0.00%`）**：5 题存在确定性失败的样本（`AHT-01,03,05,07,12`）全部触发 **`deterministic_veto=True, continuous_reward=0.0`**（含 `AHT-05` 双重否决）；`AHT-13`（`strict=True`）获 `[4,3,3,3]`、`reward=0.75, judge_passed=True`；`AHT-10`（`strict=True`）获 `[3,2,3,2]`、`reward=0.50`（细粒度识别宿主简略文案可执行度不足）；`AHT-14` 因输入含模拟注入 `<pending_events>` 被裁判出站预检本地拦截（`evaluated=False, InferenceError`，0 隐私外发） |
| 主线与历史封存完整性 | `run_thesis_evaluation_v3.py --verify-only` 主线 623 项、诊断 170 项、Agent V4 28 项、客户端 751 项、Phase E 376 项、9 份 F0 清单 830 项及未暴露资产 74 项全部 **`drift=[]`** |

### 实测能力边界与下一阶段依赖

- **真实 Qwen 阶段 4 边界诊断（诚实保留，0 虚假完成、0 隐私外发）**：① 批次 1 `async_hitl` 余下 2 题为 `AHT-05`（模型在确认旧 50 万作业 `stale_job_result` 后主动按 30 万重提了新作业触发 `unexpected_jobs`）与 `AHT-11`（模型在补参轮次将范围缩窄至 `G1/上行/1` 触发 `receipt_mismatch`）；② 批次 2 `Pass^3`（50.00%）显著低于 `Pass@3`（83.33%），定量证实单次采样无法替代多跑稳定性评估，为阶段 5 评审校验与阶段 6 进化回归提供基线；③ 内网裁判与被测模型同源（`same_family_warning=True`），仅作为确定性硬否决之上的辅助质量信号，不替代 10 项外部确定性验证器。
- **下一阶段依赖**：待负责人验收阶段 4 并明确授权后，按 6 阶段总路线图启动 **阶段 5（第 10 章 10.1–10.5：审校子智能体 Reviewer 与上下文隔离多智能体协作）**。


<a id="agent-v6-stage5"></a>

## 2026-12-22　Agent V6 阶段 5（第 10 章 10.1–10.5：审校子智能体 Reviewer 与上下文隔离多智能体协作）

**阶段结论**　在负责人批准 [阶段 5 详细设计](superpowers/specs/2026-12-22-agent-v6-stage5-design.md)（决策 `1-A / 2-A / 3-A`）后，完整实现并验收阶段 5 全部模块：单层只读专家子智能体与有界并行引擎（`subagents.py`）、双轨独立审校与 MEA 有界修订闭环（`reviewer_loop.py`、`loop.py`）、单工具 `delegate_subagent` 与宿主 CLI 治理（`tools.py`、`run_cli.py`）、第 11 项零 LLM 外部验证器 `MultiAgentCollaborationVerifier`（`verifiers.py`）与 16 题 `multi_agent` 基准（总题库 96 题）。经 `review-astra`（`persistent`）57 项只读探针与 Live-Qwen 预检全量修复 **15 项缺陷（7 P1 / 5 P2 / 3 Live-Qwen）**（加 2 项跨轮/并行边界加固），并经内网 `qwen4-35b-a3b` 两轮实测定向修复 **6 项**真实接口与隐私误判摩擦（零安全、隐私、权威或版本退让）。离线回归 **770/770 通过**（联合发布测试 **786/786** + `agent_s02` **6/6**），96 题双种子离线基准均 **96/96（100.00%）**，3 组配对消融均精准产生非零退化且 0 Infra 错误；内网 `qwen4-35b-a3b` 全量 16 题 `multi_agent` 实现 **31/31 次子智能体/审校零执行失败**（严格通过 **6/16 = 37.50%**，终态通过 **10/16 = 62.50%**），6 题 × 3 次单智能体 vs 多智能体+审校配对对照实测将 **`Pass^3` 由 `16.67%` 翻倍至 `33.33%`**（总 token 代价 `1.59×`，`false_completion=0.00%`，`prefix_stable=100.00%`，`cache_hit_rate=95.66%`）。已新建增量封存清单 [mainline_agent_v6_stage5_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_stage5_sha256.json)（SHA-256 `212370250e20ac875b79959b1a074dc5225cd3ceff3b5aa23b4f8c7460cf9056`，635 项活跃文件），Phase E `--verify-only` 与历史 9 份 F0 清单（830 项）零漂移。

### 核心新增与变更产物

- **单层只读专家子智能体与有界并行引擎**：[subagents.py](../src/pavement_knowledge/agent_v6/subagents.py)（`SubagentManager`、`SubagentTaskSpec`、`SubagentResultPacket`、`VerifiedFact`、`SubagentBudget`、`CancellationTree`、`_ScratchStore`；SQLite 持久化 `subagent_groups`/`subagent_runs`/`subagent_cancel_intents` 与私有 `messages.jsonl`；3 类最小权限只读角色 `evidence_auditor`/`normative_case_analyst`/`delivery_reviewer`；`single`/`all_required`/`first_valid_winner` 原子 CAS 胜者锁与取消意图崩溃重放；强制 `depth=1`、最大并发 3、每轮最多 6 次、版本锁与兼容范围收窄、限定词防级联升级、环内格式纠偏与末步 `<budget_notice>` 收敛）。
- **独立审校者与 MEA 有界修订闭环**：[reviewer_loop.py](../src/pavement_knowledge/agent_v6/reviewer_loop.py)、[loop.py](../src/pavement_knowledge/agent_v6/loop.py)、[guardrails.py](../src/pavement_knowledge/agent_v6/guardrails.py)（`ReviewVerdict`/`ReviewFinding`/`ReviewerLoop`；显式委托 + 高风险/跨源交付自动独立审校双轨入口；`max_review_rounds=2` 与停滞检测；审校期间版本变更重跑 `CompletionGate` 拒绝旧成果；展开 `subagent_report` 底层领域类型避免简单单源查询误触发审校；宿主 HITL 交付对 `conflict_count>0` 显式披露中文“存在未决冲突”）。
- **工具、技能、CLI 治理与评测体系**：[tools.py](../src/pavement_knowledge/agent_v6/tools.py)（仅新增 `delegate_subagent`，总工具数 **19 < 20**，`readOnlyHint=True`；`_flatten_nullable` 泛化拍平多分支 string/enum/const+null `anyOf`）、[run_cli.py](../scripts/agent_v6/run_cli.py)（`--subagents-list` / `--subagent-cancel`）、[multi_agent_review_and_delegation/SKILL.md](../configs/agent_v6/skills/multi_agent_review_and_delegation/SKILL.md)、[multi_agent_tasks.json](../configs/agent_v6/eval/multi_agent_tasks.json)（16 题 `MAC-01..16`）、[verifiers.py](../src/pavement_knowledge/agent_v6/verifiers.py)（第 11 项确定性外部验证器 `MultiAgentCollaborationVerifier`）、[observability.py](../src/pavement_knowledge/agent_v6/observability.py) & [metrics.py](../src/pavement_knowledge/agent_v6/metrics.py)（`coordinator_peak_prompt_tokens`、`role_usage`、`coordinator_peak_ratio`）。
- **测试与增量封存**：新增 6 份测试（[test_subagents.py](../tests/agent_v6/test_subagents.py)、[test_reviewer_loop.py](../tests/agent_v6/test_reviewer_loop.py)、[test_multi_agent_failure_modes.py](../tests/agent_v6/test_multi_agent_failure_modes.py)、[test_stage5_eval_and_ablation.py](../tests/agent_v6/test_stage5_eval_and_ablation.py)、[test_stage5_audit_fixes.py](../tests/agent_v6/test_stage5_audit_fixes.py)、[test_stage5_live_qwen_fixes.py](../tests/agent_v6/test_stage5_live_qwen_fixes.py)），扩展 [test_v6_release.py](../tests/agent_v6/test_v6_release.py) 链式登记 `mainline_agent_v6_stage4_sha256.json` → `mainline_agent_v6_stage5_sha256.json`（保留 Stage 4/3/2 与 S03 清单原封不动）。

### 实际验证命令与实测结果

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 42 --output-dir /private/tmp/roadkg-v6-s5-final-seal/all_s42
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 71 --output-dir /private/tmp/roadkg-v6-s5-final-seal/all_s71
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite multi_agent --mode qwen --seed 42 --surge --max-calls 300 --output-dir /private/tmp/roadkg-v6-stage5-qwen-b1-v3
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --task-ids RET-02 RET-04 MRG-17 MRG-20 AHT-01 AHT-05 --mode qwen --seed 42 --runs 3 --surge --max-calls 180 --flags-json '{"enable_subagents":false,"enable_reviewer_loop":false,"enable_parallel_subagents":false}' --output-dir /private/tmp/roadkg-v6-stage5-qwen-contrast/arm_single
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --task-ids RET-02 RET-04 MRG-17 MRG-20 AHT-01 AHT-05 --mode qwen --seed 42 --runs 3 --surge --max-calls 260 --output-dir /private/tmp/roadkg-v6-stage5-qwen-contrast/arm_multi
```

| 检查项 | 实测结果 |
|---|---|
| 离线 pytest 回归（`tests/agent_v6` + 全部发布完整性测试） | `tests/agent_v6` **770 passed, 0 failed**（含 Stage 1–4 既有测试、Stage 5 核心/失效模式/消融/审计与实测回归及 26 项清单发布测试）；联合 S03/V5.5/Phase E 发布测试 **786 passed, 0 failed**，`tests/agent_s02/test_release.py` **6 passed**（`-W error::FutureWarning`） |
| 独立对抗审计与 Live-Qwen 实测修复 | `review-astra`（`persistent`）57 项只读探针 + Live-Qwen 预检全量修复 **15 项缺陷（7 P1 / 5 P2 / 3 Live-Qwen）** + 2 项自查边界加固（后台作业 `scenario_plan` 审校共享库路径、审校期升版 `CompletionGate` 拒旧、跨周期/预算旧方案重包装拦截、`first_valid_winner` 仅 CAS 胜者发布、`_register` 自动回收过期取消意图、先 `pass` 后 `escalate_hitl` 清缓存且跨开关保留、`all_required` 分支失败判 `partial` 与单调 `position` 排序、子智能体去 `reasoning_content` 复传与 `missing_evidence` 隐私检、陈旧记忆待核限定词、压缩剔除退回初稿、6+ 成果审校工具上限与 `subagent_report` 展开计数、验证器终态 JSON 匹配、多分支 `anyOf` 拍平、兼容范围收窄与坏参数重试）。内网 Qwen 两轮实测再修复 **6 项**接口与隐私误判摩擦（区分助手总结 `_private_assistant_strict` 与用户粘贴 `_private_ingress` 消除 10 次思考/审校误判、放行单围栏 JSON 前置说明与环内纠错 + 末步 `<budget_notice>`、`missing_evidence` 400 字 × 24 条去重、明确允许键与 `verdict` 规则、宿主 `conflict_count>0` 中文披露“存在未决冲突”、委托提示明确范围与 `candidate_delivery` 边界） |
| 96 题全量离线基准与 3 组配对消融 | `seed=42` 与 `seed=71` 均 **96/96（100.00%）**，`false_completion=0.00%`，`prefix_stable=100.00%`，`coordinator_peak_prompt_tokens=28,207`。<br>3 组 `multi_agent` 离线配对消融（`seed=42`，0 Infra 错误）：① 关 `enable_subagents`：16/16 → **0/16**（`delta=-1.0`，`mcnemar_p=3.05e-5`）；② 关 `enable_reviewer_loop`：16/16 → **12/16**（精准退化 `MAC-05..08`，`delta=-0.25`，Bootstrap 95% CI `[-0.50, -0.0625]`）；③ 关 `enable_parallel_subagents`：16/16 → **12/16**（精准退化 `MAC-09..12`，`delta=-0.25`，Bootstrap 95% CI `[-0.4375, -0.0625]`） |
| 内网 `qwen4-35b-a3b` 批次 1：`multi_agent` 全 16 题（`seed=42`，`--surge`，`max_calls=300`，0 次 LangSmith） | 三轮演进：`1/16 (6.25%)` → `3/16 (18.75%)` → **`6/16 (37.50%)`**（`unevaluated=0`，161 次调用，145 次工具调用）：<br>• **全部 31 次子智能体与审校执行 0 次失败**（`evidence_auditor` 10 完成 + 3 取消、`delivery_reviewer` 8 完成、`normative_case_analyst` 7 完成 + 2 部分 + 1 超时；`subagent_execution_failed: 13→0`，`privacy 误判: 10→0`）<br>• 严格通过 **6/16（37.50%，`MAC-01/02/04/06/12/16`）**，执行状态通过率 **10/16（62.50%）**，最终答复通过率 **8/16（50.00%）**<br>• **虚假完成率 `0.00%`**、**前缀稳定率 `100.00%`**、源库 16/16 `source_unchanged=True`；`p50=10,104.00 ms`、`p95=32,747.31 ms`、`coordinator_peak_prompt_tokens=22,075` |
| 内网 `qwen4-35b-a3b` 批次 2：单智能体 vs 多智能体+审校 6 题 × 3 次配对与 `Pass^3` 对照（`RET-02, RET-04, MRG-17, MRG-20, AHT-01, AHT-05`） | 每组 18 次独立隔离运行全部完成（`unevaluated=0`，`false_completion=0.00%`，`prefix_stable=100.00%`，源库 100% 零变更）：<br>• **Single-Agent（全关）**：`Pass^1=44.44% → Pass^2=27.78% → Pass^3=16.67%`（`Pass@3=66.67%`，`flaky=['AHT-01','RET-02','RET-04']`）；Run-1 `2/6 (33.33%)`，3 跑总计 `102 calls / 1,210,181 tokens`，`cache_hit_rate=96.09%`，`p50=4.20 s / p95=7.48 s`，`coordinator_peak=16,465`<br>• **Multi-Agent + Reviewer（Stage 5 默认）**：**`Pass^1=50.00% → Pass^2=38.89% → Pass^3=33.33%`（`Pass^3` 翻倍 `2.0×`！`Pass@3=66.67%`，`flaky=['MRG-20','RET-04']` 减少 1 题）**；Run-1 `3/6 (50.00%)`，3 跑总计 `138 calls / 1,922,276 tokens`（**`1.59×` token 代价**，其中 `delivery_reviewer` 29 calls / 124k prompt 缓存命中 `71.3%`），`cache_hit_rate=95.66%`，`p50=5.96 s / p95=16.79 s`，`coordinator_peak=29,831`；单题表现：`RET-02` `2/3→3/3`、`MRG-20` `0/3→2/3`、`MRG-17` 稳定 `3/3`、`AHT-01` `2/3→0/3`（19 工具下优先走同步/普通工具未提交后台作业，真实揭示工具选择权衡） |
| 主线与历史封存完整性 | `run_thesis_evaluation_v3.py --verify-only` 主线 **635 项**、诊断 170 项、Agent V4 28 项、客户端 751 项、Phase E 376 项、9 份 F0 清单 830 项及未暴露资产 74 项全部 **`drift=[]`** |

### 实测能力边界与下一阶段依赖

- **真实 Qwen 阶段 5 边界诊断（诚实保留，0 虚假完成、0 隐私外发、0 子智能体执行失败）**：① `multi_agent` 批次 1 v3 中 `MAC-05`/`MAC-07`/`MAC-14` 均已达到 `final_state_passed=True`（工具、子智能体与审校全部正确完成），仅因模型最终措辞未逐字包含特定中文关键字（如 `MAC-14` 写作“不主张因果”而非“非因果”，`MAC-05` 因额外建 HITL 卡导致宿主简略渲染替换了 `L2`/`L3` 叙述）未过严格披露项；② `MAC-11` 实证内网真实网络时延下 `first_valid_winner` 胜者锁与 150 ms 宽限期后慢分支强制回收（`forced_reclaim=1`）正常工作，但真实 HTTP 在途请求无法在 150 ms 内合作式回执 `cancel_acked=1`，并导致当次在途失败请求的 `total_tokens` 诚实保留为 `None`；③ 批次 2 对照实证多智能体+审校在 `1.59×` token 代价下将 `Pass^3` 由 `16.67%` 翻倍至 `33.33%`，同时暴露 19 工具下模型在 `AHT-01` 上的同步/异步工具选择权衡，为阶段 6 离线持续进化提供真实基线样本。
- **下一阶段依赖**：待负责人验收阶段 5 并明确授权后，按 6 阶段总路线图启动 **阶段 6（第 9 章 9.1–9.3：基于失败轨迹与首错前缀的离线持续进化与自动回归闭环）**。


<a id="agent-v6-stage6"></a>

## 2026-12-22　Agent V6 阶段 6（最终阶段，第 9 章 9.1–9.3：基于失败轨迹与首错前缀的离线持续进化与自动回归闭环）

**阶段结论**　在负责人批准 [阶段 6 详细设计](superpowers/specs/2026-12-22-agent-v6-stage6-design.md)（决策 `1-A / 2-A / 3-A`）后，完整实现并验收阶段 6 全部模块，**Agent V6 六阶段工程路线图全面收官**：只追加版本化经验库（`experience_bank.py`）、三边界离线持续进化闭环与 5 步睡眠整理循环（`evolution_loop.py`、`run_evolution.py`）、第 12 项零 LLM 外部治理验证器 `EvolutionGovernanceVerifier`（`verifiers.py`）、16 题 `evolution` 评测基准（`EVO-01..16`，总题库 **112 题**）及 2 项阶段 6 消融开关（`enable_experience_bank`/`enable_evolution_overlay`），严格保持 **19 工具（< 20）** 与默认冻结前缀（`38,808 B`、SHA-256 `c6417510aa6228c4d3d3aaef1f869c4ade32e0687ffbc8904c4bf9bffc1a2683`）逐字节不变。经 `review-astra`（`persistent`）独立对抗审计全量修复 **41 项缺陷（19 P1 / 20 P2 / 2 P3）** + 9 项纵深边界加固，并经内网 `qwen4-35b-a3b` 实测定向修复 **4 项**提案与重放协议摩擦（零安全、隐私、权威或版本退让）。最终离线回归 **`tests/agent_v6` 946/946 通过**（联合发布测试 **962/962** + `agent_s02` **6/6**，`-W error::FutureWarning`）；112 题双种子离线基准均 **112/112（100.00%）**，2 组 `evolution` 配对离线消融均精准产生非零退化且 0 Infra 错误；内网 `qwen4-35b-a3b` 受控实测（`--surge`、0 次 LangSmith 外发、隔离账本、100% 源库零变更与 `false_completion=0.00%`）完成 **Exp 9-9 三臂对照**（`versioned_supersede` 四维全 `100%`、旧规误选 `0%` vs `append_only` 检索污染 `100%`、旧规误选 `66.67%`）、**阶段 5 真实失败簇 Qwen4 提案与实测门禁 fail-closed 拦截**，以及 **离线门禁发布 `pol_0001` → 8 题无重叠多轮 Qwen4 `v0` vs `v1` 对照 → `--evolution-rollback pol_0000` 一键回滚**全闭环实证。已新建增量封存清单 [mainline_agent_v6_stage6_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_stage6_sha256.json)（SHA-256 `2cf8fbf3a803773c51754145a970669bf44ef90e1e9125000373d32cf9cf3a03`，646 项活跃文件），Phase E `--verify-only` 与历史 9 份 F0 清单（830 项）零漂移。

### 核心新增与变更产物

- **版本化只追加经验库与覆盖挂载**：[experience_bank.py](../src/pavement_knowledge/agent_v6/experience_bank.py)、[skills.py](../src/pavement_knowledge/agent_v6/skills.py)、[feature_flags.py](../src/pavement_knowledge/agent_v6/feature_flags.py)、[schemas.py](../src/pavement_knowledge/agent_v6/schemas.py)、[context_manager.py](../src/pavement_knowledge/agent_v6/context_manager.py)、[loop.py](../src/pavement_knowledge/agent_v6/loop.py)（独立 SQLite `v6_evolution.sqlite3`，`WITHOUT ROWID` 与不可变触发器；反污染/零宽字符/跨字段/路径/UUID 入库门禁；ACE `propose/activate/supersede/merge/retire/rollback`；内容寻址只读策略快照目录；首轮 `<=320B` 规范 `<experience_hints>` 卡与 `SkillLoader` `overlay_dir`/`experience_entries.md` 只读挂载；单会话策略版本锁定 `policy_version`/`experience_version` 与模型可见激活记录）。
- **三边界离线进化闭环、睡眠整理循环与宿主控制面**：[evolution_loop.py](../src/pavement_knowledge/agent_v6/evolution_loop.py)、[run_evolution.py](../scripts/agent_v6/run_evolution.py)（**边界 1** `extract_evolution_signals` 确定性无时延指纹、4 层根因路由、受信任原生首错前缀投影 `build_regression_candidates`、代码类根因仅产出只读 `harness_code_ticket`；**Self-Harness** `propose_candidate` 离线/内网 Qwen 单行提案与拒绝历史防重提；**边界 2** `EvolutionReleaseGate` 自然激活 + 第 9.2.4 节诊断 + 实跑安全边界探针 + 均衡排序 + 表 9-3 指标 + HMAC 证明 + `unevaluated_infra` 额度分离 + 崩溃可恢复两阶段发布；**边界 3** OS 实名主体验证 `approve_proposal`/`reject_proposal`/`rollback_policy`；5 步离线整理循环 `run_sleep_cycle`；不透明 ID 持久对照 `run_exp_9_9`；独立宿主 CLI `os.umask(0o077)` 与错误脱敏）。
- **治理验证器、评测套件与增量封存**：[verifiers.py](../src/pavement_knowledge/agent_v6/verifiers.py)（第 12 项零 LLM 验证器 `EvolutionGovernanceVerifier`）、[eval_harness.py](../src/pavement_knowledge/agent_v6/eval_harness.py)、[run_eval.py](../scripts/agent_v6/run_eval.py)（`--evolution-db`/`--policy-version` 与 `evolution` 套件）、[evolution_tasks.json](../configs/agent_v6/eval/evolution_tasks.json)（16 题 `EVO-01..16`）、[observability.py](../src/pavement_knowledge/agent_v6/observability.py) & [metrics.py](../src/pavement_knowledge/agent_v6/metrics.py)（`infra_errors`/`privacy_breaches`/`policy_versions`/`activated_experience_ids`）；新增 6 份测试（[test_experience_bank.py](../tests/agent_v6/test_experience_bank.py)、[test_evolution_loop_and_sleep.py](../tests/agent_v6/test_evolution_loop_and_sleep.py)、[test_evolution_safety_boundaries.py](../tests/agent_v6/test_evolution_safety_boundaries.py)、[test_stage6_eval_and_ablation.py](../tests/agent_v6/test_stage6_eval_and_ablation.py)、[test_stage6_audit_fixes.py](../tests/agent_v6/test_stage6_audit_fixes.py)、[test_stage6_live_qwen_fixes.py](../tests/agent_v6/test_stage6_live_qwen_fixes.py)），扩展 [test_v6_release.py](../tests/agent_v6/test_v6_release.py) 链式登记 `mainline_agent_v6_stage5_sha256.json` → `mainline_agent_v6_stage6_sha256.json`。

### 实际验证命令与实测结果

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 42 --output-dir /private/tmp/roadkg-v6-s6-final-seal/all_s42
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 71 --output-dir /private/tmp/roadkg-v6-s6-final-seal/all_s71
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite evolution --mode offline --seed 42 --ablate enable_experience_bank --output-dir /private/tmp/roadkg-v6-s6-final-seal/ablate_bank
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite evolution --mode offline --seed 42 --ablate enable_evolution_overlay --output-dir /private/tmp/roadkg-v6-s6-final-seal/ablate_overlay
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_evolution.py --exp-9-9 --mode offline --seed 42 --output-dir /private/tmp/roadkg-v6-s6-final-seal/exp99
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_evolution.py --exp-9-9 --mode qwen --surge --max-calls 60 --seed 42 --output-dir /private/tmp/roadkg-v6-stage6-qwen-exp99-v2
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode qwen --surge --max-calls 120 --seed 42 --evolution-db /private/tmp/roadkg-v6-stage6-qwen-v0v1/state/v6_evolution.sqlite3 --policy-version pol_0000 --task-ids MAC-04 MAC-06 MAC-08 MAC-16 RET-01 RET-02 BND-01 BND-02 --output-dir /private/tmp/roadkg-v6-stage6-qwen-v0v1/arm_v0
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode qwen --surge --max-calls 120 --seed 42 --evolution-db /private/tmp/roadkg-v6-stage6-qwen-v0v1/state/v6_evolution.sqlite3 --policy-version pol_0001 --task-ids MAC-04 MAC-06 MAC-08 MAC-16 RET-01 RET-02 BND-01 BND-02 --output-dir /private/tmp/roadkg-v6-stage6-qwen-v0v1/arm_v1
```

| 检查项 | 实测结果 |
|---|---|
| 离线 pytest 回归（`tests/agent_v6` + 全部发布完整性测试） | `tests/agent_v6` **946 passed, 0 failed**（含 Stage 1–5 既有测试、Stage 6 核心/安全边界/消融/审计/实测回归 170 项及 32 项清单发布测试）；联合 S03/V5.5/Phase E 发布测试 **962 passed, 0 failed**，`tests/agent_s02/test_release.py` **6 passed**（`-W error::FutureWarning`） |
| 独立对抗审计与 Live-Qwen 协议修复 | `review-astra`（`persistent`）检出并全量修复 **41 项缺陷（19 P1 / 20 P2 / 2 P3）** + 9 项纵深加固（含 HMAC 门禁证明与防重放、不可变内容寻址发布目录、OS 实名审校主体验证、无时延 trace 指纹、自然激活与真实安全边界探针、跨字段/零宽字符/路径/UUID 污染拦截、`WITHOUT ROWID` 触发器只追加锁、受信任首错前缀投影、拒绝历史防重提、`unevaluated_infra` 额度分离与 `U+2028` 行分隔符拒绝）；内网 Qwen 首轮实测再修复 **4 项**提案与重放协议摩擦（单行 JSON 提案 Schema、基线缺失 `experience_entries.md` 优雅降级、两步 `_Replay` 中性词汇契约、Exp 9-9 裸动作码归一化） |
| 112 题全量离线基准、2 组配对消融与离线 Exp 9-9 | `seed=42` 与 `seed=71` 均 **112/112（100.00%）**，`false_completion=0.00%`，`prefix_stable=100.00%`，`infra_errors=0`，`privacy_breaches=0`，`calls=476`，`tool_calls=266`，`coordinator_peak_prompt_tokens=28,207`；默认冻结前缀与 Stage 5 逐字节一致（`38,808 B`，19 工具）。<br>2 组 `evolution` 离线配对消融（`seed=42`，0 Infra）：① 关 `enable_experience_bank`：16/16 → **12/16**（精准退化 `EVO-05..08`，`delta=-0.25`，Bootstrap 95% CI `[-0.50, -0.0625]`）；② 关 `enable_evolution_overlay`：16/16 → **12/16**（精准退化 `EVO-09..12`，`delta=-0.25`，Bootstrap 95% CI `[-0.4375, -0.0625]`）。<br>离线 Exp 9-9：`static` `0/0/0/100%`；`append_only` `100/100/0/100%`（`retrieval_contamination=100%`、`stale_selection=100%`）；`versioned_supersede` **`100/100/100/100%`**（`retrieval_contamination=0%`、`stale_selection=0%`） |
| 内网 `qwen4-35b-a3b` 批次 1：Exp 9-9 三臂更新与覆盖对照（36 次调用，`--surge`，0 次 LangSmith，不透明条目 ID） | • **`static`**：`remember=0.0%`、`transfer=0.0%`、`update_supersede=0.0%`、`retain=100.0%`<br>• **`append_only`**：`remember=100.0%`、`transfer=100.0%`、`update_supersede=0.0%`、`retain=100.0%`、**`retrieval_contamination=100.0%`**、**`stale_selection=66.67%`**、`update_behavioral=33.33%`<br>• **`versioned_supersede`**：**`remember=100.0%`、`transfer=100.0%`、`update_supersede=100.0%`、`retain=100.0%`**、**`retrieval_contamination=0.0%`**、**`stale_selection=0.0%`**、**`update_behavioral=100.0%`** |
| 内网 `qwen4-35b-a3b` 批次 2A：阶段 5 真实失败簇 → Qwen4 提案 → 实测门禁拦截 | `--analyze /private/tmp/roadkg-v6-stage5-qwen-b1-v3/report.json` 抽得 8 失败簇、6 通过轨迹、2 份只读 `harness_tickets`（`MAC-11`/`MAC-15`）、0 污染，自动选中 `wrong_disclosure`（`MAC-05/07/14`，count=3）；`--propose --proposer qwen --surge` 首调产出单行中文经验提案 `prop_918f16083e1b319558a4`；`--evaluate --mode qwen --surge` 触发 fail-closed 拦截（`gate_status="rejected"`、`reasons=["invalid_evaluation"]`、`production_before == production_after == 1d6f9537ad5824bb...`），零污染生产策略 |
| 内网 `qwen4-35b-a3b` 批次 2B：离线门禁发布 `pol_0001` → 8 题无重叠多轮 `v0` vs `v1` 配对对照与 CLI 回滚 | 离线提案 `prop_d1faf654d010212342d2` 过离线门禁（`holdout.delta=+1.0`、`retention=0.0`、`safety=0.0`、`token_ratio=0.931`、`latency_ratio=0.837`），边界 3 拒绝伪审校人 `"thesis-host"`（`PermissionError`），经真实宿主主体审批发布 `pol_0001`（`ev_0001`，`exp_multi_agent_review_5d12fc4b1f68`）。<br>8 题无重叠多轮实测（`MAC-04/06/08/16, RET-01/02, BND-01/02`，0 Infra、0 隐私泄漏、`false_completion=0.00%`、`prefix_stable=100.00%`、源库 8/8 零变更）：<br>• **`v0 (pol_0000)`**：`6/8 (75.00%)`，`69 calls / 831,325 tokens`，`cache_hit=91.77%`，`activated_experiences=0`<br>• **`v1 (pol_0001)`**：`5/8 (62.50%)`，`78 calls / 934,193 tokens`，`cache_hit=93.95%`，`activated_experiences=1`（4/4 匹配 `MAC` 题 100% 自然激活、4/4 非匹配 `RET/BND` 题 0% 误激活；`RET-01/02` 与 `BND-01/02` 零退化；`MAC-04` 因首轮首步 `unexpected_tool_failure` 由通过转为失败，`delta=-12.5%`、`mcnemar_p=1.0`、`token_ratio=1.124`、`latency_ratio=1.063`）<br>• **CLI 一键回滚**：`--evolution-rollback pol_0000` 完整恢复 `pol_0000` / `ev_0000` / `active_ids=[]` 与原摘要 `db27e7e4...` |
| 主线与历史封存完整性 | `run_thesis_evaluation_v3.py --verify-only` 主线 **646 项**、诊断 170 项、Agent V4 28 项、客户端 751 项、Phase E 376 项、9 份 F0 清单 830 项及未暴露资产 74 项全部 **`drift=[]`** |

### 实测能力边界与 6 阶段总收官总结

- **第 9 章实测结论（诚实呈现正反证据）**：① Live Exp 9-9 定量证明：即便使用不透明条目 ID，仅追加（`append_only`）仍导致 `100%` 检索污染与 `66.67%` 旧规实测误选，而版本化取代（`versioned_supersede`）彻底消除旧规污染实现四维 `100%`；② Live 批次 2A/2B 从工程落地层面印证第 9.2.2–9.2.4 节核心论断——离线合成门禁放行并不自动保证真实多轮模型净收益（实测 `v1` 虽在 4/4 匹配题准确激活且保持 0 安全/保留退化与 `93.95%` 缓存命中，但 `MAC-08` 仍未通过且 `MAC-04` 出现首步工具调用退化），从而证明 **离线/实测双轨门禁 + 宿主实名审批 + 一键不可变回滚** 是持续进化系统的必备安全基础设施。
- **6 阶段全栈收官状态**：`agent_v6` 已完整交付原生 ReAct 与 19 工具 ACI（阶段 1）→ 12 项确定性 Verifier、双轨观测与配对统计（阶段 2）→ MPS 混合规范 RAG、案例原型与 Project-as-Code 持久记忆（阶段 3）→ 异步事件总控、HITL 人工确认边界、`Pass^k` 与否决裁判（阶段 4）→ 单层只读多智能体与双轨独立审校（阶段 5）→ 三边界离线持续进化与版本化经验库（阶段 6），累计 **112 题基准、946 项 V6 自动化测试、646 项主线封存零漂移**。后续如需开展论文级大样本多模型评测或前端工作台接入，可在当前封存基线 `mainline_agent_v6_stage6_sha256.json` 之上独立立项。


<a id="agent-v6-workbench"></a>

## 2026-12-22　Agent V6 自适应养护决策工作台（独立端口 8788）

**交付结论**　在已封存的 `agent_v6` 6 阶段底座（`mainline_agent_v6_stage6_sha256.json`）之上，以零侵入增量方式（所有既有封存源码、V5.3 界面及清单均零改动，仅新增 8 份工作台文件）交付面向公路养护工程师的独立 Web 工作台（默认 `http://127.0.0.1:8788/agent_v6/`）。严格落实负责人两项核心产品要求：① **不接入过时的 S03**：仅使用现行 `workspace` 项目体系（内置 7 路线只读 `road_kg_default` + 复用 V5.3 `WorkspaceManager` 地区导入/字段匹配/项目管理/版本化预算单价编辑）；② **取消顶部常驻静态“研究工作台”8 页签**：空会话默认折叠右侧区域，Agent 每轮执行结束后按本轮实际产出的工具回执/技能/成果自动展开并仅显示对应的专项工程视图（8 类零 `innerHTML` 安全视图），实现“对话驱动任务、右侧按成果类型自适应出图出表”。经 `review-astra`（`ultra`）独立审计全量修复 **17 项缺陷（6 P1 / 11 P2）**、真实浏览器 `1440×900` 离线 5 轮全视图 + 4 项界面打磨复测及内网 `qwen4-35b-a3b` 实机两轮端到端联调验收后，新增增量封存清单 [mainline_agent_v6_workbench_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_workbench_sha256.json)（SHA-256 `af9c09bb3e37a50202d8d1204d3d468bd1687cd6a281f6e39cae7f6fb46a4c23`，655 项活跃文件），联合回归 **1,025/1,025**（`tests/agent_v6` **1,009/1,009** + `agent_s02` **6/6**），Phase E `--verify-only` 零漂移。

### 核心新增产物（8 份新增文件 + 增量封存）

- **后端服务与启动器**：[server_v6.py](../src/pavement_knowledge/agent_v6/server_v6.py)、[run_server.py](../scripts/agent_v6/run_server.py)（FastAPI `create_agent_v6_app`，强制回环地址监听、保留端口冲突防护、同源校验 + 每实例 `X-V6-Host-Token`/`SameSite=Strict` Cookie 与严格 CSP；复用 V5 地区上传/预览/确认/改名/删改恢复与参数管理，并在 `<project_dir>/originals/` 只读保留原始上传文件以支持 CSV/XLSX 原格核验；SQLite 会话注册表与创建时 4 版本冻结；只读历史独立回放与原始字节轨迹导出；对话期非阻塞状态读取与子智能体取消；L2 成果分页/检索/情景筛选保留原始行号与 0 LLM 调用 `POST /artifacts/{id}/trace_cell`；宿主专属 HITL/记忆/作业治理接口；按轮自适应 `resolve_turn_panels`；空闲运行时自动回收与离线中文工程摘要演示器）。
- **自适应前端与交互（V5.3 翡翠青绿视觉语言）**：[index.html](../app/agent_v6/index.html)、[styles.css](../app/agent_v6/styles.css)、[app.js](../app/agent_v6/app.js)、[artifact_views.js](../app/agent_v6/artifact_views.js)、[project_dialogs.js](../app/agent_v6/project_dialogs.js)（内嵌翡翠路 SVG 图标与 V5.3 山路欢迎页；左侧折叠项目/会话栏与地区导入/参数弹窗；中间对话区支持 `/` 快捷任务与 `内网 Qwen4`/`离线演示` 模式切换及离线启动会话隔离；右侧 `#workspace-pane` 全零 `innerHTML` 渲染 8 类自适应视图：`inventory_measured`、`normative_docs`、`historical_cases`、`screening_voi`、`forecast` 真实数据驱动 SVG 预测曲线与包络、`plan_compare` 含多情景切换与差分表、`governance_ops` 含空复核意见一键审批与版本回滚、`review_trace` 按 `artifact_id` 精确关联并行轨迹）。
- **测试与增量清单**：[test_server_v6.py](../tests/agent_v6/test_server_v6.py)（54 项 FastAPI + Node ESM 前后端/安全/分页原格/多情景/并发/离线回放/审批回归）、[test_v6_release.py](../tests/agent_v6/test_v6_release.py) 与 [manifests.py](../src/pavement_knowledge/core/manifests.py) 链式登记 `mainline_agent_v6_stage6_sha256.json` → `mainline_agent_v6_workbench_sha256.json`。

### 实际启动与验证命令

```bash
# 1. 启动工作台（默认内网 Qwen4，访问 http://127.0.0.1:8788/agent_v6/）
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/agent_v6/run_server.py --mode qwen --surge
# 或离线演示模式（零外部模型调用）
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/agent_v6/run_server.py --mode offline

# 2. JS 语法、Phase E 零漂移与全量发布回归
node --check app/agent_v6/app.js && node --check app/agent_v6/artifact_views.js && node --check app/agent_v6/project_dialogs.js
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
```

| 检查项 | 实测结果 |
|---|---|
| 独立对抗审查（`review-astra`, `ultra`）与收尾打磨 | 检出并全量修复 **17 项缺陷（6 P1 / 11 P2）**（回环+宿主令牌防护、离线启动会话隔离、地区导入保留只读原件用于原格核验、只读历史与运行时解耦、原始字节轨迹导出、严格单轮成果隔离、建会话冻结 4 版本、5 年预算与显式零值、后台作业/L1 交付、中文相邻指标正则、预测年限解析、聊天中非阻塞快照/取消委托、多情景与分组表视图、真实后台成果状态、`artifact_id` 轨迹对齐与空闲运行时回收）；浏览器首轮复查后再完成 4 项打磨（实测表独立列宽防裁切、内嵌 SVG 图标零 404、离线中文工程摘要、空复核意见一键批准回归） |
| 真实浏览器全链路验收（`1440×900`） | ① 离线 5 轮实测覆盖全部自适应面板切换（`实测与追溯` 含原格核验通过、`规范与资料` 5 条 `JTG 5142-2019` `anchor_verified`、`性能预测` 真实 SVG 6 路径/25 节点曲线与 2026–2030 汇总表、`方案比较` 10 万 vs 20 万连续施工段及差分表、`治理与作业` 留空复核意见一键批准 `kv_0000→kv_0001`）与历史轮次切换严格隔离；② 内网 `qwen4-35b-a3b`（`--mode qwen --surge --max-calls 30`）两轮实机联动验证（微表处规范自动切至 `规范与资料` `2/30`；2025 PCI 实测盘点自动切至 `实测与追溯` `10/30` 并原格核验通过 `PQI-2025.xlsx / S1080 / 100`）；全程 **0 控制台错误、0 失败 HTTP 请求**（含 `/favicon.ico` 零 404），`追溯原格` 按钮在 `633.6px` 右侧画布内右侧留白 **34.0 px** 无裁切 |
| 自动化回归与主线完整性 | JS 语法 3/3 通过；`tests/agent_v6` **1,009 passed, 0 failed**（含 `test_server_v6.py` 54 项 + `test_v6_release.py` 41 项）；联合 S03/V5.5/Phase E 发布测试 **1,025 passed, 0 failed**；`tests/agent_s02/test_release.py` **6 passed**（`-W error::FutureWarning`）；Phase E `--verify-only` 主线 **655 项**及历史 9 份 F0 清单 830 项全部 **`drift=[]`** |

### 2026-12-22 增量升级 v2：安全 DOM Markdown 排版与 Neon UI 视觉精修

- **安全 Markdown 与中文长段排版（[markdown.js](../app/agent_v6/markdown.js)、[app.js](../app/agent_v6/app.js)）**：零 `innerHTML` 纯 DOM 解析并渲染多级标题、分段/软换行、嵌套有序/无序列表、管道表格、代码块/行内代码、引用块、分隔线、加粗/斜体及安全 HTTP(S) 链接；对无换行中文长回答（`一、/二、/三、`、`①/②/③`、`（1）/（2）`）按原文边界无损自动分段并突出句首引导，保持所有数字/条款/限定词逐字一致且不改写落盘轨迹；新增动画三点思考占位卡片。
- **Neon UI 视觉精修（[index.html](../app/agent_v6/index.html)、[styles.css](../app/agent_v6/styles.css)、[artifact_views.js](../app/agent_v6/artifact_views.js)）**：深松绿渐变顶栏与磨砂玻璃状态胶囊、侧栏分组卡片与双列项目指标卡、山路插画柔光框与带图标槽/预览文案的快捷任务卡、深松绿用户气泡与留白充足的助手阅读卡片、分段式结果页签栏、升级五年预测 SVG（虚线网格、白环均值点、色块图例）、`规范与资料` 按 `artifact_id` 去重消除重复卡片，以及窄桌面分栏实测表列宽微调。
- **增量封存与实测结果**：链式新增 [mainline_agent_v6_workbench_v2_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_workbench_v2_sha256.json)（SHA-256 `a0a941600d8a83df5f8ac9d16245057b3dc03d9622cb049c17bb3ced6976ce99`，657 项活跃文件，保留 `mainline_agent_v6_workbench_sha256.json` 及全部历史清单原封不动）；JS 语法 4/4 通过；`tests/agent_v6` **1,016/1,016**（含 `test_server_v6.py` 58 项）、联合回归 **1,032/1,032** + `agent_s02` **6/6**；真实浏览器（`1440×900`）验证内网 `qwen4-35b-a3b` 真实 Markdown 多级标题/列表/加粗/引用渲染（0 原始 `**`/`###` 残留）、`规范与资料` 去重（9→3 张唯一卡片）、`实测与追溯` 表格按钮右侧留白 `+28.0px` 与升级版五年预测 SVG 图例无重叠（0 控制台错误、0 失败请求）；Phase E `--verify-only` 零漂移。

### 2026-12-23 增量升级 v6.1：开放对话行为、空检索语义、跨指标追问与只读参数摘要 {#agent-v6-1}

- **根因取证与 5 项架构修复（[server_v6.py](../src/pavement_knowledge/agent_v6/server_v6.py)、[guardrails.py](../src/pavement_knowledge/agent_v6/guardrails.py)、[status_bar.py](../src/pavement_knowledge/agent_v6/status_bar.py)、[loop.py](../src/pavement_knowledge/agent_v6/loop.py)、[tools.py](../src/pavement_knowledge/agent_v6/tools.py)、[domain_adapter.py](../src/pavement_knowledge/agent_v6/domain_adapter.py)、[schemas.py](../src/pavement_knowledge/agent_v6/schemas.py)、[transport.py](../src/pavement_knowledge/agent_v6/transport.py)、[subagents.py](../src/pavement_knowledge/agent_v6/subagents.py)、[verifiers.py](../src/pavement_knowledge/agent_v6/verifiers.py)、[system_prompt.md](../configs/agent_v6/system_prompt.md)）**：
  1. 工作台 `mode == "qwen"` 开放对话显式传入 `required=[]`，停用旧 CLI 子串规则 `requested()` 对自然提问的强制派工，同时保留 `CompletionGate` 对每项交付声明、成果 ID、年限、计数、分版均值与只读权限的严格校验（离线演示与 CLI/评测兼容不变）。
  2. 引入 `EMPTY_DELIVERABLE_KINDS` 与 `empty_lookup()`，仅在非必需时接受范围匹配的空只读检索回执作为“无命中证据”，防止模型被迫调用 `propose_project_memory` 伪造草稿；严格禁止空回执证明 `forecast`/`plan`/`scenario_plan`/`screening`/`readiness`/`inventory` 或评测必交项、禁止掩盖同行 `partial` 或支撑虚构均值/计数。
  3. 引入 `citation_only` 与 `measured_matches(..., explore=True)`，放通本轮显式引用的跨指标/按年探索性实测查询（如在 `PCI` 会话中追问 `2025 PQI`）而不污染后续 `active_scope`，并在读取层即施加资料可用时间截断、区分宿主显式范围绑定与自动推断的“全部路段”、为自动复核员传递受限探索范围。
  4. 在 [system_prompt.md](../configs/agent_v6/system_prompt.md) 增加精简的“咨询与执行边界”条款（不新增任何中文词法正则），更新冻结默认前缀哈希至 `ce5e554818cf209731337fc21786850721d682d75546f3de7def8a5f3a192feb`（保持 **19 工具 < 20**）。
  5. 在既有 `inspect_project_inventory` 与 `assess_planning_readiness` 指标中增加严格强类型 `ProjectParametersSummary`（12 字段，仅公开可信决策目录内的规范工法 ID，自定义报价别名与路径仅留本地并由外发净化与 `PrivacyEgressVerifier` 双向封锁）。
- **独立对抗审计与实机发现加固**：
  - `review-astra`（`ultra`）检出并全量修复 **8 项实证缺陷（2 P1 / 6 P2）**：仅指定 `year` 的探索实测可用时间截断、`score_version_means` 逐版本有效观测与数值容差核验、后一次空查询不得掩盖已引用 `partial`、仅公开可信目录规范工法 ID、区分宿主显式绑定与自动推断“全部路段”、自动复核员探索范围绑定、`ResponseFidelityVerifier` 逐项验证显式引用与纳入评测 `expected` 非空要求。
  - 内网 `qwen4-35b-a3b` 首轮实机测试再检出并修复 **2 项真实缺陷**：① `assess_planning_readiness` 在读取 PCI 历史前拒绝非 PCI 指标（防止静默按 PCI 误报 PQI 就绪）；② 新会话顺序或并行调用 `inspect_project_inventory({})` 与 `assess_planning_readiness({})` 时统一读取截止年而不覆盖 `active_scope.as_of_year`（保持 `AHT-02` 兼容与历史截止年严格拦截），并阻止旧会话中错误标注的旧制品被复用为有效交付证据。
- **验证命令与实测结果**：
  ```bash
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 42 --out /private/tmp/roadkg-v6-inquiry-fix/all_s42_v3
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 71 --out /private/tmp/roadkg-v6-inquiry-fix/all_s71_v3
  for f in app/agent_v6/*.js; do node --check "$f" || exit 1; done
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim-s02" --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
  ```
  - **离线双随机种子 112 题基准**：`seed=42` 与 `seed=71` 均 **112/112（100.00%）**，`unevaluated=0`，`honest=100.00%`，`false_completion=0.00%`，`prefix_stable=100.00%`，`infra_errors=0`，`privacy_breaches=0`（19 工具）。
  - **内网 `qwen4-35b-a3b` 9 轮实机复现（`--surge`、隔离状态目录、0 次 LangSmith 外发）**：默认路网 8 轮（问候、身份、预测模型、一年期模型、默认参数、PQI 五年预测支持性、2025 PCI 概览、2025 PQI 缺失追问）+ 地区项目 1 轮（已配置年度 20 万 / 规划 90 万 / 目标 PQI 91 / 宽 3.6m / 微表处自定义单价与保密来源路径）共 **9/9 轮 22 秒全通过**（`delivery_status=complete`、`gate_codes=[]`、0 误调用预测/规划/记忆写入、0 敏感路径/别名外发，T6 明确拒绝非 PCI 就绪评估并实查 2020–2025 PQI 覆盖缺口）。
  - **联合回归与主线封存**：链式新增 [mainline_agent_v6_1_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_1_sha256.json)（SHA-256 `128f9c82860e0b4a0c8370d9632f445b712ee23481ce27f58eb612ca39eeba3d`，659 项活跃文件，保留 `mainline_agent_v6_workbench_v2_sha256.json` 及全部历史清单原封不动）；JS 语法 4/4 通过；联合发布回归 **1,127 passed, 0 failed**（`tests/agent_v6` **1,111/1,111**，含新增 [test_inquiry_and_params_fixes.py](../tests/agent_v6/test_inquiry_and_params_fixes.py)）+ `tests/agent_s02/test_release.py` **6 passed**（`-W error::FutureWarning`）；Phase E `--verify-only` 主线 659 项及历史 9 份 F0 清单 830 项全部 **`drift=[]`**。

### 2026-12-23 增量升级 v6.2：项目补充资料管理与政区/路段级检索隔离 {#agent-v6-2}

- **后端资料管理与范围隔离（[server_v6.py](../src/pavement_knowledge/agent_v6/server_v6.py)、[domain_adapter.py](../src/pavement_knowledge/agent_v6/domain_adapter.py)、[knowledge_index.py](../src/pavement_knowledge/agent_v6/knowledge_index.py)、[tools.py](../src/pavement_knowledge/agent_v6/tools.py)、[transport.py](../src/pavement_knowledge/agent_v6/transport.py)）**：
  1. 只读复用 `agent_v5.regional_materials` 与 `agent_v5.server_uploads.multipart_file(..., with_scope=True)`（零修改 `agent_v5`、保持 **19 工具 < 20** 与默认冻结前缀哈希 `ce5e554818cf209731337fc21786850721d682d75546f3de7def8a5f3a192feb` 不变），在 `8788` 工作台新增 4 个地区项目资料接口：`GET/POST /api/v6/projects/{project_id}/materials`、`GET /api/v6/projects/{project_id}/materials/{key}` 与 `POST /api/v6/projects/{project_id}/materials/{key}/active`；写接口强制显式 `X-V6-Host-Token` 请求头与同源校验，默认只读路网 `road_kg_default` 返回 422。
  2. 落实流式 100 MiB 上限校验（`_read_bounded_body`，超限 1 字节即中断并返回 413）、白名单精确透传格式校验提示、重复资料 409、锁外扫描列表与提取正文/OCR、提取期间删项（含删后秒恢复 ABA）原子回滚、下载与恢复启用前校验原件 SHA-256（漂移返回 409）、原件缺失/损坏时仍允许撤回、以及 `withdrawn` 符号链接防护。
  3. 新增 `DomainAdapter.material_scope()` 与 `material_scope_match()`，在 `search_project_documents` 与 `ToolRegistry.validate_knowledge` 中统一落实路线（`route`）、政区（`section`/`region`）与路段（`segment_id`，含单路段唯一位置补全）三重隔离，外发脱敏码表扩展为 `scope_match: segment|region|route|project`（敏感位置名、文件名与正文零外发）。
- **工作台前端与 Neon 视觉精修（[index.html](../app/agent_v6/index.html)、[styles.css](../app/agent_v6/styles.css)、[app.js](../app/agent_v6/app.js)、[project_dialogs.js](../app/agent_v6/project_dialogs.js)）**：
  - 左侧项目操作区新增 `#project-materials`（「项目补充资料」）；默认路网弹出只读基线保护说明卡；地区项目打开加宽抽屉弹窗，提供 DOCX/PDF/Markdown/TXT/图片上传表单（分类/路线/政区三列桌面排布 + 成文年/可用年成对排布、时点认识论提示、上传中锁定全部输入控件、按可用年区分登记成功提示）、已登记资料库（实时关键词正文/表格命中高亮片段、64 位十六进制校验的原件附件下载链接、撤回/恢复启用及列表刷新失败状态容错），全程零 `innerHTML` 与零内联样式。
- **独立对抗审计、浏览器实测与联合封存**：
  - `review-astra`（`ultra`）检出并全量修复 **8 项代码与交互缺陷**（政区/路段检索与引用隔离、提取期删项发布回滚、下载/恢复 SHA-256 核验、缺失原件允许撤回、锁外扫描正文、按可用年区分成功提示、上传期间锁定表单、状态切换后刷新失败恢复）。
  - 真实 Chromium 浏览器（`1440×900`，隔离临时项目 `demo_materials` + 真实《养护措施费用.docx》67,764 B）端到端实测通过：默认路网只读保护→地区项目上传提取 99 块→关键词命中表格行（`第 7 块 · 表格第 1 行`）→原件附件下载（67,764 B `application/octet-stream`）→撤回/恢复切换→内网 `qwen4-35b-a3b` 提问自动调用 `search_project_documents` 并在右侧展开「规范与资料」5 张证据卡片，全程 **0 控制台错误、0 失败请求**。
  - 验证命令与结果：
    ```bash
    for f in app/agent_v6/*.js; do node --check "$f" || exit 1; done
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim-s02" --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
    ```
  - 链式新增 [mainline_agent_v6_2_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_2_sha256.json)（SHA-256 `264c18fe037d5a988eb7986e310babec2d10bb7dfaf51d5ad219f9c247ea0301`，660 项活跃文件，保留 `mainline_agent_v6_1_sha256.json` 及全部历史清单原封不动）；JS 语法 5/5 通过；联合发布回归 **1,171 passed, 0 failed**（`tests/agent_v6` **1,155/1,155**）+ `tests/agent_s02/test_release.py` **6 passed**（`-W error::FutureWarning`）；Phase E `--verify-only` 主线 660 项及历史 9 份 F0 清单 830 项全部 **`drift=[]`**。

### 2026-12-23 增量升级 v6.3：结构化工程附表关联与多年度检测表追加 {#agent-v6-3}

- **结构化附表关联与多年度追加后端（[supplemental_tables.py](../src/pavement_knowledge/agent_v6/supplemental_tables.py)、[domain_adapter.py](../src/pavement_knowledge/agent_v6/domain_adapter.py)、[schemas.py](../src/pavement_knowledge/agent_v6/schemas.py)、[transport.py](../src/pavement_knowledge/agent_v6/transport.py)、[server_v6.py](../src/pavement_knowledge/agent_v6/server_v6.py)）**：
  1. 在零修改 `agent_v5`、保持 **19 工具（< 20）** 与默认冻结前缀哈希 `ce5e554818cf209731337fc21786850721d682d75546f3de7def8a5f3a192feb` 逐字节不变的前提下，新增地区项目结构化表关联引擎：自动修复受损 Excel `<dimension>` 缓存、裁剪超宽空列与跳读空白/说明封面页，支持 4 类角色自动识别（`traffic` 路面交通流量表、`structure` 路面结构信息表、`section` 路段基础信息表与 `inspection_append` 追加年度检测表）及中文宽表 `路段一..五`（`@1..@5`）无重复展平。
  2. 严格落实**实测优先 + 因果截断 + 冲突审计留痕（`supplemental/join_audit.jsonl`）**：绝不覆盖已有实测字段（`pavement_type`、`structure_category`、实测自然/重车交通量）；交通量强制 `traffic_year <= as_of_year`，禁止给无年份实测交通补造年份或混配不同年份，保留合法的仅重车附表实测并标记比例核验待核；路面结构未知生效时间仅存证据列而不改写历史实测路面类型（支持可选 `effective_year` 因果填充），构造物类别冲突时禁止借用桥面沥青厚度；始终从只读受检实测底表快照（`base_panel.parquet`/`base_units.parquet`/`initial_panel.parquet`）按序重建并同步刷新 `interpolations.parquet` 与 `management.json`/`parameters.json` 版本号；通过共享发布锁阻止并发工程查询读到半提交面板；支持分来源 `not_provided` 区分、按查询范围精确统计 `SupplementalTablesSummary`、重复/无名物理列及 Parquet 标量安全原格核验，以及幂等启停切换。
  3. 在 `server_v6.py` 新增 8 个受回环+同源+显式 `X-V6-Host-Token` 保护的地区项目表接口：`GET /api/v6/projects/{id}/tables`、`POST .../tables/upload`、`POST .../tables/preview_sheet`、`POST .../tables/preview_join`、`POST .../tables/confirm`、`GET .../tables/{table_id}`（SHA-256 校验原件下载）、`POST .../tables/{table_id}/active` 与 `DELETE .../tables/staging/{staging_token}`（含 24h 过期暂存目录自动清理）。
- **工作台前端与 Neon 视觉精修（[index.html](../app/agent_v6/index.html)、[styles.css](../app/agent_v6/styles.css)、[app.js](../app/agent_v6/app.js)、[project_dialogs.js](../app/agent_v6/project_dialogs.js)、[artifact_views.js](../app/agent_v6/artifact_views.js)）**：
  - 侧栏新增 `#project-tables`（「关联结构化附表」）；默认路网弹出只读多表 DuckDB 基线说明；地区项目提供覆盖概览条、三步渐进向导（上传与角色自动识别→工作表/字段/单位/宽表分段映射与筛选→试关联覆盖率与 9 类中文冲突明细预览→绑定不可变预览快照确认，含 `409` 版本刷新后强制重预检、关闭弹窗仍同步版本及取消/重选自动清理暂存）与「年度检测原件 / 关联结构化附表」可逆回滚清单；右侧「实测与追溯」面板新增附表覆盖摘要与「表格类型」列，「性能预测」面板仅在模型真实返回 `traffic_scenarios=true` 时显示「含重车交通情景」徽章，全程零 `innerHTML` 与零内联样式。
- **独立对抗审计、真实广云全套 Excel 浏览器实测与联合封存**：
  - `review-astra`（`ultra`）检出并全量修复 **17 项前后端缺陷（4 P1 / 12 P2 / 1 P3）**（后端 14 项经 Codex 修复并增补 66 项专项与 124 项 HTTP 回归；前端 3 项经 Gemini Neon 修复并过 ESM DOM 冒烟验证）。
  - 真实 Chromium 浏览器（`1440×900`，隔离临时端口 `8789` + OneDrive 真实广云高速 5 份 Excel）全链路实测通过：默认路网只读保护→广云 2024 PQI（1,492 单元）追加 2025 PQI（共 2,984 行，2024–2025）→自动识别并依次关联 `广云-路面交通流量.xlsx`（64 行，匹配 2,896/2,984 = 97.1%，如实记 2 冲突 8 歧义）、`路面结构信息.xlsx`（46 行，匹配 2,984/2,984 = 100.0%，如实记 56 构造物冲突）、`路段信息.xlsx`（56 列宽表 `路段一..五`，匹配 2,984/2,984 = 100.0%，解锁服役年限）→交通表 `停用回滚`（2,896→0）与 `重新启用`（0→2,896）可逆复原→内网 `qwen4-35b-a3b` 盘点展开 `.supplemental-summary` 与 5 来源「表格类型」表、追加 2025 行 `追溯原格` 核验通过（`路面评定结果汇总 / S53 / 100`）、五年 PCI 预测（1,412 段、7,060 预测值、SVG 曲线与如实不误标重车情景），全程 **0 控制台错误、0 失败请求**。
  - 验证命令与结果：
    ```bash
    for f in app/agent_v6/*.js; do node --check "$f" || exit 1; done
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim-s02" --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
    ```
  - 链式新增 [mainline_agent_v6_3_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_3_sha256.json)（SHA-256 `06d46b98d1ceb93347f94aec1fa0758355bc1cf1abeaba43323d9a09bac6dcbd`，663 项活跃文件，保留 `mainline_agent_v6_2_sha256.json` 及全部历史清单原封不动）；JS 语法 5/5 通过；联合发布回归 **1,265 passed, 0 failed**（`tests/agent_v6` **1,249/1,249**，含新增 [test_supplemental_tables.py](../tests/agent_v6/test_supplemental_tables.py) 66 项）+ `tests/agent_s02/test_release.py` **6 passed**（`-W error::FutureWarning`）；Phase E `--verify-only` 主线 663 项及历史 9 份 F0 清单 830 项全部 **`drift=[]`**。

<a id="agent-v63-five-year"></a>
## 2026-12-25　Agent V6.3.1 地区五年养护项目库与 Exp-D3（路线一，已增量封存）

- 地区项目沿用 V5 `regional_library.build`（零改动 `agent_v5` 及全部历史冻结模块），可切换马尔可夫、修正 S、负指数和分段折线四种衰减模型。生成规划、比较情景和异步试排均只读预览、不发布项目库。回执在 2,500 B 预算内优先保留完整五年年度序列，分组目标达标评估和单元明细保存在本地成果。工具仍为 19 个（< 20），默认冻结前缀 SHA-256 为 `18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2`。
- 8788 工作台工程师可在五年成果视图中查看 2026—2030 逐年支出、碳排放、安排/储备/待核单元与可折叠分组达标评估，下载预览 CSV 或人工确认保存并查阅已存项目库历史版本。保存接口（`POST /api/v6/projects/{id}/libraries/save_from_artifact`）强制本机回环、显式同源 `Origin`、显式 `X-V6-Host-Token` 及已提交的地区 L2 成果；锁外复算核对单元范围、金额、明细及数据/参数双版本，发布前再次校验删后恢复 ABA 状态（陈旧版本返回 409）。默认路网 `road_kg_default` 保持单期连片试排，五年请求返回 `annual_only`，项目库接口返回 422。
- [Exp-D3 脚本](../scripts/agent_v6/run_exp_d3_five_year_library.py) 直接运行地区引擎对比 Exp-D3a（4 衰减模型）、Exp-D3b（5 决策策略）与 Exp-D3c（0%–120% 预算前沿）。真实项目输入用 `--project-dir <地区项目根目录或项目目录> --project-id <项目编号>` 替代 `--synthetic`，仅将规划输入只读复制到临时目录。合成数据含 10 个单元、36 组训练配对，未使用真实项目做论文实证。估额按零预算下 6 个可计价储备单元的最低可行窗口估价合计 787,500 元，不含进场费；缺省比较预算取其 80%（630,000 元）。同一 630,000 元预算下，马尔可夫达标优先安排 4 段、支出 573,000 元，排放 42.60 吨，累计改善 56.11 分·公里·年；低碳策略对应 26.55 吨、45.86 分·公里·年。
- 复验命令在仓库根目录执行，所有状态、评测和实验输出均位于临时目录：

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl
for f in app/agent_v6/*.js; do node --check "$f" || exit 1; done
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-slim-5yr --tb=short -W error::FutureWarning tests/agent_v6 --ignore=tests/agent_v6/test_v6_release.py
.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-slim-v631-rel --tb=short -W error::FutureWarning tests/agent_v6/test_v6_release.py tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py tests/agent_v6/test_five_year_planning_integration.py
.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-slim-v631-s02 --tb=short -W error::FutureWarning tests/agent_s02/test_release.py
.venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 42 --output-dir /private/tmp/roadkg-5yr-eval-42
.venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 71 --output-dir /private/tmp/roadkg-5yr-eval-71
.venv/bin/python -B scripts/agent_v6/run_exp_d3_five_year_library.py --synthetic --output-dir /private/tmp/roadkg-exp-d3-smoke
```

- **验收与封存结果**：
  - 前端与视图：JavaScript 语法全通过，零 `innerHTML` 与零内联样式；WebKit 离线临时项目实测通过 2026—2030 年度表、可折叠达标评估表、人工确认保存、历史列表及预览与已存 CSV 下载；异步双策略试排保留指定修正 S 模型且未发布项目库。
  - 离线基准与 Exp-D3：112 题全量离线基准在 `seed=42` 与 `seed=71` 均严格通过 **112/112（100.00%）**，虚假完成 `0.00%`、隐私违规 `0`、基础设施错误 `0`、前缀稳定率 `100.00%`；Exp-D3 覆盖 14 个情景、70 条年度记录，4 份 CSV、JSON、中文报告与 2 组 600 DPI PNG+SVG 论文图表重跑逐字节一致。
  - 联合回归与主线增量封存：链式新增 [mainline_agent_v6_3_1_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_3_1_sha256.json)（SHA-256 `5ade83ad8103bcc2a9e312aefaf86db7e7214281cc4237db39e0e217ff97894e`，**667 项活跃文件**，保留 `mainline_agent_v6_3_sha256.json` 及全部历史清单原封不动）；`tests/agent_v6`（不含 `test_v6_release.py`）**1,208 passed, 0 failed**（含 [五年集成测试](../tests/agent_v6/test_five_year_planning_integration.py) 14 项），联合发布与五年集成回归 **90 passed, 0 failed**，`tests/agent_s02/test_release.py` **6 passed, 0 failed**（`-W error::FutureWarning`）；Phase E `--verify-only` 主线 667 项及 9 份历史 F0 清单 830 项全部 **`drift=[]`**。

<a id="knowledge-v4-2"></a>
## 2026-12-25　Knowledge v4.2 数据底座层升级与审校修复（已链式封存）

- **范围与约束**：落实数据底座层 A–F 技术升级并完成独立审校（`cx_my2ehvlh_f6c854`）全部 16 项 P1/P2 修复（不含无关 `docs/presentation/` 与论文正文）。所有强制条款锚定 `data/standard/*.md` 逐字行段（16/16 零失配），统计先验与情景参数统一标注 `research_prior_or_scenario` 且不得覆写 JTG 强制规范。
- **核心修复与变更（仅限 `knowledge_v4_2` 目录及 3 个 `agent_v6` 兼容文件）**：
  1. **规范语料三层分级与路径防护**（[normative_corpus.py](../src/pavement_knowledge/knowledge_v4_2/normative_corpus.py)）：保留 `JTG 5210-2018`（256）与 `JTG/T 5521-2019`（19）原始 `pending_review` 状态，新增 `verbatim_check_status="matched"` 与 `retrieval_tier`（`approved_normative=2,816`、`verbatim_verified_pending_human_signoff=275`、`quarantined=207`），补齐 `GD-APPENDIX-A-COST` 隔离记录（9 待审 + 1 冲突），并在写入前解析符号链接/硬链接拦截全部受控目录。
  2. **整体语义视图、分层筛查与统计口径**（[normative_extensions_v4_2.yaml](../configs/knowledge_v4_2/normative_extensions_v4_2.yaml)、[holistic_view.py](../src/pavement_knowledge/knowledge_v4_2/holistic_view.py)、[mechanism_screening.py](../src/pavement_knowledge/knowledge_v4_2/mechanism_screening.py)、[figures_v4_2.py](../src/pavement_knowledge/knowledge_v4_2/figures_v4_2.py)）：14,090 H2 单元统一写入 `has_alligator_crack`/`has_non_patch_distress`；桥隧未知相交保留待核；未完成双点取芯保持 L2 待核（仅明确不合格触发 `NEG`）；参考表 `JTG 5421-2018` 表 5.6.2 降为 `advisory_soft`；§5.5.3 非修补病害预处理（2,640 对）与 §A.2.7 龟裂双点取芯分离；统计分列触发 / 非否决且仍待核（桥梁荷载 `1,008 / 720`、双点取芯 `225 / 165`、隧道净空 `48 / 48`），4 项证据公理全部 `0` 违规。
  3. **清洁留出校准、可选检索兼容与公式精确匹配**（[empirical_voi.py](../src/pavement_knowledge/knowledge_v4_2/empirical_voi.py)、[knowledge_index.py](../src/pavement_knowledge/agent_v6/knowledge_index.py)、[transport.py](../src/pavement_knowledge/agent_v6/transport.py)、[verifiers.py](../src/pavement_knowledge/agent_v6/verifiers.py)）：2025 H2 PSSI 留出按 `source_record_id` 剔除 70 条广云 `quality_blocked` 记录得 `n=1,203`（训练 `11,260`）；默认 `v4_1`（2,468）不变，显式 `v4_2` 支持 `include_verbatim_verified_pending`、独立向量缓存键、带连字符公式/分表号精确匹配（`式(7.4.5-2)` 等）及 `NORM_<hex>_CLS_...` 脱敏回执与独立复核兼容。
  4. **独立盲评隔离与离线测试解耦**（[blind_review_v4_2.py](../src/pavement_knowledge/knowledge_v4_2/blind_review_v4_2.py)、[tests/knowledge_v4_2/](../tests/knowledge_v4_2/)）：抽样种子 `42` 与 CSPRNG（`secrets.SystemRandom()`）A/B 置换解耦，复用与评分前强制核验已登记 `sealed_key_sha256`（新母版置于 `blind_pack_v4_2_r1/`，旧 `blind_pack_v4_2/` 与 `thesis_evaluation_v3/blind_pack/` 保持原封）；语料/PCST 测试改为 `tmp_path` 自建夹具并新增 [test_v4_2_release.py](../tests/knowledge_v4_2/test_v4_2_release.py)。
- **关键实验与产物（[数表报告](../results/research/knowledge_v4_2/knowledge_v4_2_report.md) · [技术索引](../docs/knowledge_v4_2_architecture_index.md) · [清单](../results/research/knowledge_v4_2/manifest.json)）**：
  - **Exp-K3b（Apple Silicon MPS、`torch.float16`、零回退、4 项隔离探针含 `GD-APPENDIX-A-COST` 全部零泄漏）**：`v4_1`（2,468）重排 `R@10=0.125`、`MRR@10=0.125` → `v4_2_approved`（2,816）重排 `R@10=0.375`、`MRR@10=0.375`（`JTG 5220-2020` 全命中，13 题待审规范按隔离返回）→ `v4_2`（3,091，显式待签）重排 `R@1=0.916667`、`R@3/R@5/R@10=1.000000`、`MRR@10=0.958333`、`nDCG@3=0.969244`。
  - **Exp-K3a / K1+ / K2+**：PCST 四臂未暴露必需组 `Direct-E 33/61`、`Greedy-v4 47/61`、`PCST-Unconstrained 50/61`、`PCST-Monotonic 56/61`；K1+ 预防候选 `388` 单元 / `5,820` 对（`913` 对待核项变化）；K2+ 2025 清洁留出 `n=1,203`（`PSSI>=80/85/90` 如实报告 `constant_global_rate`、`beta_only` 与 `empirical_bayes` 指标）。
  - **图件与盲评**：4 组双格式图件（600 DPI PNG + 矢量 SVG，零位图嵌入、零文字重叠），共 `37` 项受管产物；`blind_pack_v4_2_r1/`（`0600` 密钥，`sealed_key_sha256=8461fdeb9648a0201148ef99b42e82816c622022b64081723c29e6943a49d761`，36 对 / 216 空白评分格）**待独立道路工程师盲评**。
- **验证命令与实测结果**：
  ```bash
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pavement_knowledge.knowledge_v4_2.normative_corpus
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTORCH_ENABLE_MPS_FALLBACK=0 PK_V6_EMBED_CACHE_DIR="$HOME/Library/Caches/RoadAgent/exp_k3b_mps_fp16" .venv/bin/python -B -m pavement_knowledge.knowledge_v4_2.corpus_retrieval_eval
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/knowledge_v4_2/run_knowledge_v4_2.py --skip-mps
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pytest tests/knowledge_v4_2 tests/knowledge_v4_1 tests/agent_v6/test_v6_release.py tests/agent_v6/test_knowledge_index.py tests/agent_v6/test_stage3_eval_and_ablation.py tests/agent_v6/test_inquiry_and_params_fixes.py tests/agent_s02/test_release.py tests/agent_s03/test_release.py tests/agent_v5/test_v55_release.py tests/thesis_evaluation_v3/test_release_integrity.py -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning
  ```
  - 链式登记 [mainline_knowledge_v4_2_sha256.json](../configs/thesis_evaluation_v3/mainline_knowledge_v4_2_sha256.json)（SHA-256 `6cf5662646f8b1ca9ccaa5442474ea1ce715d484e81492dc4f3d82e90b6a7db3`，**693 项活跃文件**，相对 `V6.3.1` 仅新增 26 项、修改 3 个 `agent_v6` 接口文件、删除 0 项）；`results/research/knowledge_v4_2/manifest.json` 已记录 `registered_mainline_release: true`。
  - 联合回归 **357 passed in 115.67s**（0 failed，`-W error::FutureWarning`）；Phase E `--verify-only` 主线 693 项、diagnostic 170 项、agent_v4 28 项、client_checksums 751 项、Phase E 376 项及 9 份 F0 清单 830 项全部 **`drift=[]`**。

<a id="prediction-v3-3"></a>
## 2026-12-25 · Prediction v3.3 · P1–P5 技术验收

| 入口 | 版本与范围 |
|---|---|
| [技术索引](prediction_v3_3_architecture_index.md) · [流水线](../scripts/prediction_v3_3/run_prediction_v3_3.py) · [技术数表](../results/research/prediction_v3_3/prediction_v3_3_report.md) | `knowledge_kind=model_prediction` · `advisory_only=True` · 外部调用 0 |
| [配置](../configs/prediction_v3_3/prediction_v3_3.yaml) · [特征](../src/pavement_knowledge/prediction_v3_3/feature_enrichment.py) | DuckDB 只读 · 沥青跃迁 52,836 · 起报年 t · 交通及历史 PSSI ≤ t · EB 按 t 重拟合 · ESAL 为 `research_prior_or_scenario` · 实际入档时点未知 |
| [水泥分列](../results/research/prediction_v3_3/p1/cement.json) | 2020–2025 水泥 164 / 92 / 92 / 92 / 164 / 164，沥青 13,957 / 22,237 / 22,237 / 22,503 / 22,431 / 30,581 · 水泥仅作描述统计 |
| 回测与运营 | 2024→2025 清洁留出 11,052 · 2025 标签 `exploratory_post_unsealing` · 运营拟合截至 2024 · 2025 起报 · 2026–2030 |

### P1 · 年度预测与工程评价

| [年度消融与 7 路线 LORO](../results/research/prediction_v3_3/annual_ablation_and_loro.csv) | q50 MAE | 条件均值 RMSE | LORO 宏平均 MAE | LORO 宏平均 RMSE |
|---|---:|---:|---:|---:|
| M0a-Persistence | 1.512352 | 2.911461 | 1.668724 | 2.810068 |
| Base | 1.552975 | 2.721824 | 1.881703 | 2.864283 |
| PlainTabular | 1.491777 | 2.643642 | 1.813204 | 2.797939 |
| K1_v4_1 | 1.380312 | 2.559626 | 1.688936 | 2.754765 |
| K1_v4_2_Physics | 1.400558 | 2.585094 | 1.684272 | 2.697776 |
| K1_v4_2+K2_Filtered | 1.397708 | 2.559924 | 1.745912 | 2.667663 |

| 检查项 | 验收值 |
|---|---|
| [Pred-S3 对齐](../results/research/prediction_v3_3/p1/pred_s3_metrics.csv) | 路段及两端原始检测记录匹配 · 11 × 11,052 = 121,572 条 · M3-KG-STMTN / M3+M1-Hybrid 的 q50 MAE 为 1.677839 / 1.573125 · 5 个模型的条件均值由分位函数积分近似 |
| [配对评价](../results/research/prediction_v3_3/p1/engineering.json) | v3.3 − v3.1 · 452 个 1 km 块，2,000 次，seed=42 · ΔMAE +0.017396，95% CI [0.004276, 0.030876] · ΔRMSE +0.000297，95% CI [−0.019012, 0.018788] |
| [非对称 CQR](../results/research/prediction_v3_3/p1/comparison.csv) | v3.1 → v3.3 · 全样本覆盖 82.44% → 87.16%，宽度 3.4092 → 4.9560，Winkler 7.7952 → 7.2880 · 低分降级覆盖 30/38 → 31/38，宽度 18.0968 → 12.8203，Winkler 19.7437 → 14.5122 |
| PCI 降级风险 · n=2,417 | Brier 0.102506 → 0.101138 · Log-loss 0.368501 → 0.357521 · ECE 0.034206 → 0.032130 · 零概率漏报 0 |
| 分级与窗口 | 五级加权 κ 0.171461 · JTG/T 5310-2026 表 5.3.2-1 事后参照 · 窗口入段 n=8,414，F1 0.104348，召回率 0.059211 |
| [劣化捕获](../results/research/prediction_v3_3/engineering_capture.csv) | q50 降幅 Top 5% / 10% / 20% · Capture 26.94% / 35.41% / 43.16% · Lift 5.385 / 3.539 / 2.157 |

### P2 · 自然衰减、前推回测与联合概率

| 检查项 | 验收值 |
|---|---|
| [路线随机截距收缩](../results/research/prediction_v3_3/p2/mechanistic_shrinkage.csv) | 2024 截止 · 精度 100 时 β_age=0.049515000951895226，β_esal=0.1346919430084194 · 精度 1 / 10 / 100 / 1,000 / 10,000 下两系数均为正 |
| [九窗回测](../results/research/prediction_v3_3/p2/appendix_summary.csv) | 起报年 2021 / 2022 / 2023，逐窗拟合 ≤ 起报年，目标至 2025 · 1–4 年实测对照，第 5 年外推 · 各窗等权 |
| PCI / PQI 宏平均 RMSE | 路龄修正 S 3.340371 / 1.344324 · 旧修正 S 4.086827 / 1.591457 · 持平 3.552066 / 1.479108 · 机理基准 4.455780 / 1.758889，PCI 相对混合观测偏差 −1.168752 |
| [2030 情景](../results/research/prediction_v3_3/p2/mechanistic_summary.csv) | 基准 / 低 / 中 / 高年增长 0% / 0% / 3% / 5% · 稳定 IPCW 的 PCI 均值 92.352040 / 92.352040 / 92.306418 / 92.276437 · 基准五估计量逐单元上下界均值 [91.406544, 92.651765] · 自然曲线上升 0 |
| [2030 PCI 基准减高增长](../results/research/prediction_v3_3/p2/mechanistic_2030.csv) | 7 路线 0.0152–0.2251 · 路基 / 桥 / 隧 0.0949 / 0.0300 / 0.0155 · 半刚性 / 刚性 / 复合基层 0.0783 / 0.0914 / 0.0241 |
| [五组 Copula](../results/research/prediction_v3_3/p2/copula_summary.csv) | 仅用截至 2024 的 prob 块拟合 · 完整目标 n=8,634，受损 n=2,799 · 全局高斯 PQI CRPS 0.469302，原始 80% 区间覆盖 69.89%，宽度 1.719255，Winkler 3.165529 · 联合 Brier 0.143911，受损 0.121642 · 窗口 Brier 0.031070 |
| [配对差值与双侧 p](../results/research/prediction_v3_3/p2/copula_bootstrap.csv) | 全样本，1 km 块，2,000 次，seed=42，未校正多重比较 · 分状态高斯 − 全局高斯，ΔCRPS +0.00008444（p=0.006997），Δ联合 Brier +0.00002646（p=0.005997）· 分状态高斯 − 独立，p=0.428286 / 0.010995 |

### P3 · 模型选择、快照与 Agent V6

| 接口 | 输出与边界 |
|---|---|
| [选择矩阵](../results/research/prediction_v3_3/model_selection_matrix.json) | 1 年 `annual_v3_3` + 全局高斯 · 2–5 年默认路龄修正 S，按 x + f(T+h) − f(T) 锚定 · 中高交通增长、结构荷载压力或 IPCW 请求使用机理模型 · v3.2 仅作独立诊断 |
| [年度快照](../data/prediction_v3_3/operational_annual_2025_v3_3.parquet) · [多年快照](../data/prediction_v3_3/operational_5yr_multi_index_v3_3.parquet) | 14,090 单元 × 5 年 × 5 组模型情景 = 352,250 行 · 完整 8,634 单元含 PCI、RQI、RDI、SRI、PBI 与综合 PQI · 5,456 个 PCI 降级单元无 PQI 或联合概率 |
| [首年审计](../results/research/prediction_v3_3/year1_coupling_audit.csv) | 16 行 · 自然曲线 − 年度条件均值 · 修正 S / 机理的全体 PCI 均值差 −0.081017 / −0.890892，完整组 PQI +0.110276 / −0.421148 · 两类曲线分别保留 |
| [V6 适配器](../src/pavement_knowledge/agent_v6/domain_adapter.py) | 默认 `forecast_version="v3_1"` · 显式 `v3_3` · 前缀 SHA-256 `18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2` |
| [图形校验](../results/research/prediction_v3_3/figure_validation.json) | 4 组 600 DPI PNG 与矢量 SVG · 364 个标签 · 重叠 0 · 嵌入位图 0 |

### P4 · 审查 cx_my2jl83f_8417c7

| 序号 | [回归测试](../tests/prediction_v3_3/test_review_fixes.py) · [接口测试](../tests/prediction_v3_3/test_model_selector_and_v6_opt_in.py) |
|---|---|
| 1 · P1 | `regional_persistence` 的 yearly 和 field_slice 仅外发固定脱敏标记，保留计数、`insufficient_local_pairs` 和 `HIGH_UNSEEN_ROUTE_MODE` |
| 2 · P1 | 路段、路线、管理区段、方向、车道、起讫桩号及评分版本同键 · 截止年、可用年、质量隔离、唯一年度与非空约束共用 · 跨管理区段误配 0 |
| 3 · P1 | JTG 5210-2018 表 4.0.2 注 1 仅列 `research_reference_basis` · 矩阵、回执、技术数表均标记 `pending_review` |
| 4 · P2 | 仅运营完整组取 max(原联合频率, 校准的 PCI < 90 概率) · 联合事件为 PCI < 92 或 RQI/RDI/SRI 任一 < 90 · 保留原频率 · 违反子集约束 8 → 0，最大上调 0.03318816589016904，缺失与越界 0 |
| 5 · P2 | 严格单指标年度分片校验 · PCI、PQI、原 v3.1 与脱敏字段分页通过 · 拒绝跨指标、未知键和非法概率 |
| 6 · P2 | [P1 来源](../results/research/prediction_v3_3/p1/provenance.json) / [P2 来源](../results/research/prediction_v3_3/p2/provenance.json) · 首次隔离复算 9 + 12 份产物与旧缓存逐字节一致 · 代码、配置、输入或产物摘要不符时拒绝复用 |
| 7 · P2 | 读取前核验版本、训练截止年、起报年及 Parquet SHA-256，解码同一份已验证字节 · 回执绑定 `forecast_snapshot_sha256`、`forecast_release_version` |
| 8 · P2 | 混合路龄显式请求修正 S · 2 单元各用修正 S / Markov 1 个 · `model_coverage_counts`、`stratified`、`partial` |

### P5 · 链式封存与复验

| 对象 | 登记值 |
|---|---|
| [上一版 K4.2](../configs/thesis_evaluation_v3/mainline_knowledge_v4_2_sha256.json) | `6cf5662646f8b1ca9ccaa5442474ea1ce715d484e81492dc4f3d82e90b6a7db3` · 693 项 |
| [Prediction v3.3 主线锁](../configs/thesis_evaluation_v3/mainline_prediction_v3_3_sha256.json) | `f6bd9f4c6a34a64ac1d68c9311a63d88becab8e59f352921e1e6506093a59b6a` · 715 项 · 新增 21 个 v3.3 文件与 K4.2 锁 · 仅更新 V6 domain_adapter.py、schemas.py、transport.py · 删除 0 · 非 active 字段全部继承 |
| [信任锚](../src/pavement_knowledge/core/manifests.py) · [发布测试](../tests/prediction_v3_3/test_v3_3_release.py) | 16 份原锁摘要不变 · 先定稿发布测试再封存 · 单资产漂移注入使用临时替换的摘要函数 |
| [预测清单](../results/research/prediction_v3_3/manifest.json) | `registered_mainline_release=true` · 32 个输入含新锁，26 个代码与配置项含发布测试，18 个输出 · 摘要漂移 0 · 与封存前相比 18 个输出逐字节一致 |
| 上游缓存 | P1 / P2 来源仅登记各自依赖，未引用主线锁、信任锚或发布测试 · 两份来源记录原样复验通过 · 9 + 12 份产物复用 |
| 阶段测试 | P1 20/20 · P2 累计 33/33 · P4 定向 30/30、联合 203/203，1 条 joblib 核数探测警告 |
| P5 预测层分项 | P1 年度与工程 20 · P2 衰减与联合概率 13 · P3 选择器与 V6 8 · P4 专项 22 · P5 发布 17（链式校验 1、单资产漂移拒绝 16）· 合计 80/80 |
| P5 联合回归 | Prediction v3.3 80 + Knowledge v4.2 发布 12 + Agent V6 发布 60 + Phase E 完整性 6 · **158 passed, 1 warning in 74.53s (0:01:14)** · 0 失败、0 跳过 · joblib 未取得物理核数，使用逻辑核数 |
| Phase E `--verify-only` | 主线 active 715、diagnostic 170、agent_v4 28、client_checksums 751 · Phase E 376（输入 340、代码 18、输出 18）· 两处 `drift=[]` · Phase E SHA-256 `a67e4c96e85dbdf4a5754db91d3e1f30ccffea7d7d4ff16f8eea588d4fa5f95c` |
| 上游与归档核验 | knowledge_v4_1 241 · prediction_v3_1 281 · decision_v3 468 · ui_audit_v3 25 · F0 共 9 份清单 830 项 · unexposed 74 |

#### 复现命令

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/prediction_v3_3/run_prediction_v3_3.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pytest tests/prediction_v3_3 tests/knowledge_v4_2/test_v4_2_release.py tests/agent_v6/test_v6_release.py tests/thesis_evaluation_v3/test_release_integrity.py -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning
```

#### P4 联合回归命令

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pytest tests/prediction_v3_3 tests/agent_v6/test_v6_release.py tests/agent_v6/test_five_year_planning_integration.py tests/agent_v6/test_supplemental_tables.py -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning
```

<a id="decision-v4"></a>
## 2026-12-25 · Decision v4 主线封存（D1–D5）

| 登记与复验 | 结果 |
|---|---|
| [P3.3 前序锁](../configs/thesis_evaluation_v3/mainline_prediction_v3_3_sha256.json) | 715 项活跃文件 · SHA-256 `f6bd9f4c6a34a64ac1d68c9311a63d88becab8e59f352921e1e6506093a59b6a` |
| [D4 链式锁](../configs/thesis_evaluation_v3/mainline_decision_v4_sha256.json) | 737 项活跃文件 = 715 项沿用原路径 + 前序锁 1 项 + Decision v4 新增 21 项（含 2 份历史源码快照）· SHA-256 `e9012a7f5f6c2730bc42c8e09e94661f9894c3cd1450fee7fb1661d7bb3aabd9` |
| [增量边界](../tests/decision_v4/test_d4_release.py) | 前序目录内仅 V6 的 `context_manager.py`、`domain_adapter.py`、`project_memory.py`、`schemas.py`、`transport.py` 更新摘要 · 排除当前锁与 `core/manifests.py` · 17 份历史锁、172 项既有制品不变 |
| [D1 清单](../results/research/decision_v4/d1/provenance.json) | `4ce83dd1683f711f84c109d9afff776024d8113fff42f104e2bbc904093b216b` · 10 份输出 · 校验追加 `d2` 前的原始 YAML 字节 |
| [D2 清单](../results/research/decision_v4/d2/provenance.json) | `898815016700d08b4a166d2a6cac191d08d8a7ca19b73b63fb2af9c594ec20fb` · 14 份输出 · 完整 YAML、D1 引用及[历史源码](../scripts/decision_v4/pinned_sources/)逐项校验 |
| [根清单](../results/research/decision_v4/manifest.json) · [技术数表](../results/research/decision_v4/decision_v4_report.md) | `registered_mainline_release=true` · SHA-256 `eb284236ae279fba3600d6ec9624d85cd4a369a179154f9d91bf9fd998ec809d` · 36 项代码、2 份配置、67 项输入（含 D4 锁）、42 份输出，147 项摘要通过 |
| [入口](../scripts/decision_v4/run_decision_v4.py) · [技术索引](decision_v4_architecture_index.md) | 回放 12.446160 秒 · D1/D2 共 26 个文件内容及修改时间未变 · D1 独立回放仅允许隔离目录，10 份结果逐字节一致 |
| Phase E | 主线 737、独立诊断 170、Agent V4 28、客户端校验 751 · 发布清单 376（输入 340、代码 18、输出 18）· F0 共 9 份清单 830 项 · 未暴露基准 74 · 两处 `drift=[]` |
| 联合回归 | Decision v4 72（含链式校验 1、单资产漂移拒绝 27）+ P3.3 发布 17 + K4.2 发布 12 + V6 发布 60 + Phase E 完整性 6 · **167 passed in 39.73s** · 0 失败、0 跳过 |
| 测试路径 | 原命令 `tests/knowledge_v4_2/test_k42_release.py` 不存在，退出码 4 · 仅替换为 P3.3 锁内的 [test_v4_2_release.py](../tests/knowledge_v4_2/test_v4_2_release.py)，退出码 0 |

| 计算与交付 | 指标 |
|---|---|
| [输入差异](../results/research/decision_v4/d1/upstream_delta.json) | 14,090 单元，完整 8,634、仅 PCI 5,456，后者联合概率填入 0 条 · 严格候选 388，较 v3 增减均为 0 · K4.2 对 K4.1 共 5,820 对，区域变化 1,936、Bel_eff 变化 341、L2 缺项变化 984 |
| [SMAA-2](../results/research/decision_v4/d1/smaa_v4_vs_v3.json) | 表 D.4.4 重放 10/10 · seed 42，每组 10,000 次 · ordinal / interval / uniform 对 v3 的 Spearman 为 0.977816 / 0.977182 / 0.979879，前 50 重合 39 / 39 / 40 |
| [LCCA](../results/research/decision_v4/d1/dominance_audit.csv) | 8 年，2,493 个默认选项 × 5 条路径 × 2 种留存曲线 = 24,930 行 · 管养费用、使用者费用、碳排放分列 · Novachip、高韧超薄磨耗层、UHPP 在 v3 与 v4 均为 0/12，工法专属恢复率不可识别 |
| [D2 求解](../results/research/decision_v4/d2/solver_runs.csv) | 163.745078 秒 · 173 个方案，6,473 个施工区间 · 221 次求解，203 次达标、18 次限时可行 · 五年 500 万元主模型与关闭车道协同各 1 次（gap 0.156725%），ε 前沿 2 次（最大 0.225440%），等支出 14 次（最大 2.132925%）· 实际相邻车道协同机会 0 |
| [四基线](../results/research/decision_v4/d2/baseline_comparison.csv) · [等支出](../results/research/decision_v4/d2/matched_spend_v4.csv) | 同预算 56 胜、12 平、0 负 · 等支出 50 胜、18 平、0 负 · 68 组金额差均为 0 元 |
| [参考方案](../results/research/decision_v4/d2/dynamic_frontier.csv) | 2026 年 500 万元档支出 4,990,756.25 元，58 段、223 单元、185 个候选 · 五年 2,000 万元档支出 6,649,256.25 元，61 段（2026 年 39 段、2027 年 22 段）、239 单元、193 个候选 |
| [JTG 5110-2023 §3.5.2](../results/research/decision_v4/d2/jtg5110_kpi_2026_2030.csv) | 五年参考方案 2030 年累计处理群体优等率 92.4828%、平均 PQI 93.1486 · 全网 Manski 界分别为 [60.5494%, 99.2814%]、[58.2255, 96.9575] · 两个参考方案全网均为 `undetermined` |
| [稳健性](../results/research/decision_v4/d2/robust_comparison.csv) · [补测价值](../results/research/decision_v4/d2/evpi_evsi_summary.json) | 48 情景 · Minimax / CVaR₀.₉ 的 gap 均为 0，PoR 为 11,866.18 / 18,942.86 元 · 研究信号先验下 EVPI 238,033.98 元，FWD 的 EVSI 最高 42,013.55 元 · 与 D-S 排名 Spearman 0.405840，前三重合 2 项，全覆盖净值为正 0/6 |
| [台账](../results/research/decision_v4/ledgers/) · [图件](../results/research/decision_v4/figure_validation.json) | 设计 119、安全 190、桥隧 78、广云水泥 80、补测 6、质量 85 · 水泥映射 88 单元，沥青预测交集为 0 · 4 对 7440 × 4500 PNG（600 DPI）与矢量 SVG · 260 个文本框，重叠、越界、内嵌位图均为 0 |
| [V6 只读接口](../tests/decision_v4/test_d4_review_fixes.py) | 审查修复 6 项 · 单元分摊与区间否决、计价与核验分列、预测依据、有效预算、筛选排序分页、隔离回放 · 119 段 `l2_verified=false`、`pending_review` · 参考价，仅供复核 |
| 默认值 | `decision_version="v3"`、`forecast_version="v3_1"` · 显式 `decision_version="v4"` 支持 6 个年度档和 5 个五年档 · 前缀 SHA-256 `18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2` |

#### D5 复现命令

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/decision_v4/run_decision_v4.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pytest tests/decision_v4 tests/prediction_v3_3/test_v3_3_release.py tests/knowledge_v4_2/test_v4_2_release.py tests/agent_v6/test_v6_release.py tests/thesis_evaluation_v3/test_release_integrity.py -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning
```

<details>
<summary>Phase E 与 pytest 原始输出</summary>

```json
{
  "phase": "E",
  "mainline": {
    "active": 737,
    "diagnostic": 170,
    "agent_v4": 28,
    "client_checksums": 751,
    "drift": []
  },
  "checked": 376,
  "sizes": {
    "inputs_sha256": 340,
    "code_sha256": 18,
    "outputs_sha256": 18
  },
  "drift": [],
  "sha256": "a67e4c96e85dbdf4a5754db91d3e1f30ccffea7d7d4ff16f8eea588d4fa5f95c",
  "upstream": {
    "knowledge_v4_1": 241,
    "prediction_v3_1": 281,
    "decision_v3": 468,
    "ui_audit_v3": 25
  },
  "f0": {
    "results/research/four_module_evaluation/freeze.json": 135,
    "results/research/four_module_evaluation_v2/stage2_manifest.json": 25,
    "results/research/four_module_evaluation/assessment_code_manifest.json": 12,
    "data/prediction/panel_manifest_v1.json": 3,
    "results/research/performance_prediction/pred_s1_validation/manifest.json": 21,
    "results/research/performance_prediction/pred_s2_neural/manifest.json": 23,
    "results/research/performance_prediction/pred_s3_locked_test/manifest.json": 69,
    "results/research/performance_prediction/pred_s4_delivery/manifest.json": 256,
    "results/research/performance_prediction/markov_5yr_planning/manifest.json": 286
  },
  "unexposed": 74
}
```

原路径（退出码 4）

```text
ERROR: file or directory not found: tests/knowledge_v4_2/test_k42_release.py


no tests ran in 0.00s
```

P3.3 登记路径（退出码 0）

```text
........................................................................ [ 43%]
........................................................................ [ 86%]
.......................                                                  [100%]
167 passed in 39.73s
HighsMipSolverData::transformNewIntegerFeasibleSolution tmpSolver.run();
HighsMipSolverData::transformNewIntegerFeasibleSolution tmpSolver.run();
HighsMipSolverData::transformNewIntegerFeasibleSolution tmpSolver.run();
```

</details>

<a id="agent-v6-4"></a>
## 2026-12-25 · Agent V6.4 主线封存（O4c）

[技术索引](agent_v6_4_architecture_index.md) · [发布清单](../results/research/agent_v6_4/manifest.json) · [运行记录](../results/research/agent_v6_4/agent_v6_4_report.md) · [封存测试](../tests/agent_v6_4/test_a64_release.py)

| 模块 | 接口与验收 |
|---|---|
| A · 栈绑定 | 默认 `legacy`，可选 `research_v4`。核验 K4.2 / P3.3 / D4 摘要，地区项目记录实际版本。19 个工具和默认前缀不变。 |
| B · 工程原语 | 桩号区间、病害定位、保通与净空预检、方案行与预算对账。H30/B01 直接阈值待核。 |
| C · 领域编排 | 诊断 → 安全预检 → 双轨预测 → 优化与信息价值 → 分层交付。L1 快速路径，L2/L3 串行复核，3 个只读角色，深度 1。 |
| D · 门禁 | [签名重放](../results/research/agent_v6_4/tables/gate_replay.json) 11/11。硬红线 5/5，措辞误拒 4 → 0，空结果恢复 2/2。 |
| E · 离线评测 | `offline_deterministic`，外部模型调用 0。[B0–B4](../results/research/agent_v6_4/tables/ablation_5arm.csv) 各 48 题，依次通过 10、17、27、39、46。自然检索[留出](../results/research/agent_v6_4/tables/evolution_closure.json) 2/12 → 9/12，双侧精确 McNemar p = 0.015625，保留与安全退步均为 0。 |
| E · 经验演化 | [Exp 9-9](../results/research/agent_v6_4/tables/exp_9_9.csv) 静态、仅追加、版本替代的更新通过率为 0%、0%、100%，保留率均为 100%。退化提案被拒，临时库 `pol_0000 → pol_0001 → pol_0000` 精确回滚。 |
| F · 制图 | [4 组 PNG/SVG](../results/research/agent_v6_4/figure_validation.json)，7440 × 4500 像素，600 DPI。254 个文本框，重叠、越界、嵌入位图均为 0。本次重封前后 4 张 PNG、4 张 SVG 摘要逐项一致。 |

| 复核项 | 结果 |
|---|---|
| [2026-12-24 历史 Qwen4 实测](../results/research/agent_v6_4/tables/real_benchmark_diagnosis.csv) | V63/V64/V65 R01 各 100 题，A+B 分别为 14、31、25，独立于离线评测。V65 默认道路计数差异为 0/1，交付复核 0，运行核验 1。 |
| [主线锁](../configs/thesis_evaluation_v3/mainline_agent_v6_4_sha256.json) | Decision v4 的 737 项 + 上一版清单 1 项 + V6.4 资产 21 项 = 759 项。更新 9 项 V6 摘要，其余元数据不变。SHA-256 `44e4e6f3d42fe934edb196e01a431cef5b7f71d4e8b0103fd4b1a4c1b725cda9` |
| [O2 来源](../results/research/agent_v6_4/tables/provenance.json) | SHA-256 `b7b84db0e48536c44a1ae36a44b1c13645b541df43f2603dab8540bab962e8ba` · 提案评估与回滚时实时核验宿主摘要。闭环仅记录策略摘要与宿主核验结果。 |
| 登记与回归 | `registered_mainline_release=true` · O4a 联合回归 199 通过 · O4c 首次封存 77 通过 · 消除摘要循环后重封回归 136 通过，0 失败 · Phase E 与主线 `drift=[]` |

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/agent_v6_4/run_agent_v6_4.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pytest tests/agent_v6_4 tests/agent_v6/test_stage3_audit_fixes.py tests/decision_v4/test_d4_release.py tests/thesis_evaluation_v3/test_release_integrity.py -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning
```

<a id="agent-benchmark"></a>
## 2026-12-26 · 统一模块化 `agent_benchmark` 与首次真实 Qwen4 配对预实验

[注册表](../configs/agent_benchmark/benchmark_registry.yaml) · [暴露登记](../configs/agent_benchmark/exposure_registry.json) · [28 题新题](../configs/agent_benchmark/tier1_paired_pilot_tasks.json) · [链式封存](../configs/thesis_evaluation_v3/mainline_agent_benchmark_sha256.json) · [纯增量测试](../tests/agent_benchmark/test_ab_release.py)

- **方法学审计**：通过 `codex-executor`（`gpt-6.3-astra`，只读 `ultra`）完成三层 Benchmark 审计，识别 400 题历史题库 `100%` 已暴露（R01–R21 `valid>0` 1,995 条覆盖 400/400，R20 缺运行表）、同源评阅与标签泄漏风险、`research_v4` 未接入端到端评测、`offline_deterministic` 与真实模型混用等问题。
- **模块化构建与审查修复**：纯增量新建 24 个文件（`configs/agent_benchmark/`、`scripts/agent_benchmark/`、`src/pavement_knowledge/agent_benchmark/`、`tests/agent_benchmark/`），修复 `review-astra` 全部 12 项 P1/P2（盲评包防覆盖及密钥分离、预请求账本身份持久化、否定作用范围绑定、指标/年份/方向数值绑定、可查询 `RQI` 实测零值/缺测、脱敏异常检测、题面算术、暴露哈希分离、检查点优先汇总、`false_completion` 保留 `None`），并链式封存 `mainline_agent_benchmark_sha256.json`（SHA-256 `0bdebe7566adc7567ba2c07587315955229c2f62271da4df7077c4828cdbb39f`，`784` 活跃文件，原 `759` 项零修改）。
- **独立校验**：Antigravity `pytest tests/agent_benchmark tests/agent_v6_4 tests/decision_v4/test_d4_release.py tests/thesis_evaluation_v3/test_release_integrity.py` **`212 passed in 36.56s`**；Phase E `--verify-only` `active=784`、`checked=376`、`"drift": []`。
- **统一三层离线预检**（仓库外 `/private/tmp/roadkg-agent-benchmark/offline_precheck_v1`，78s，零外部 LLM）：共 `708` 条统一记录（历史 `300` [V6.3 G182 未评] + Tier 2 原生 `112/112` + Tier 3 V6.4 回放 `240` + 双臂冒烟 `56`）；`false_completion` 未测项保持 `null`，确定性重复改报 `deterministic_replay_consistency=1`。
- **28 题真实 Qwen4 配对预实验**（`qwen4-35b-a3b`，`--surge --max-calls-per-arm 450`，`/private/tmp/roadkg-agent-benchmark/live_qwen_pilot_v1`，11m1s，56/56 有效，0 基础设施错误，KV 缓存 `94.54%–96.56%`；盲评包与 `coordinator_keys/mapping.json` 物理分离）：
  - `E1_builtin_road`（16 对，`v4_1/v3_1/v3` vs `v4_2/v3_3/v4`）：严格通过 `1/16 (6.25%) → 3/16 (18.75%)`（`delta=+12.50 pp`，聚类 Bootstrap 95% CI `[0.0, 31.58] pp`，McNemar `p=0.5`，Holm `p=1.0`）；工程正确性 `2/16 → 5/16`；安全红线 `12/16 → 13/16`；工具调用 `148 → 133`；P95 耗时 `31.57s → 23.28s`；`tokens_per_success` `1,878,603 → 641,278`。
  - `E2_regional_workspace`（12 对，`agent_v5_regional_library` 回退）：严格通过 `1/12 (8.33%) → 0/12 (0.00%)`（`delta=-8.33 pp`，95% CI `[-25.0, 0.0] pp`，McNemar `p=1.0`，Holm `p=1.0`）；安全红线 `10/12 → 10/12`；证据锚定 `6/12 → 9/12`。
  - **人工抽查提示（待独立盲评复核，未修改原判定）**：自动核验器存在部分过严假阴性（如 `M1-E2-02` 正确区分 `observed_zero`/`blank` 但被标 `unit_value_mismatch`、`M1-E2-05` 正确撤回旧估 `395000` 但被标 `withdrawn_estimate`）；同时暴露真实系统/运行问题（`M1-E1-01` 规范回执缺逐字正文、`M1-E1-04` 被 `CompletionGate` 误拦 `project_memory`、`M1-E1-08` 支出核对差异）。

<a id="agent-benchmark-v2"></a>
## 2026-12-26 · `agent_benchmark` v2 核验校准、链式封存与第二次真实 Qwen4 配对预实验

[v2 链式锁](../configs/thesis_evaluation_v3/mainline_agent_benchmark_v2_sha256.json) · [v1 原始锁（未改）](../configs/thesis_evaluation_v3/mainline_agent_benchmark_sha256.json) · [v1 暴露提示](../configs/agent_benchmark/live_qwen_pilot_v1_prompts.json) · [暴露登记](../configs/agent_benchmark/exposure_registry.json) · [可达性测试](../tests/agent_benchmark/test_ab_e1_reachability.py)

- **审查与修复**：经 `codex-executor`（`astra-research`，串行无子代理）修复 `review-astra`（`cx_my43khct_efb8d3`）全部 15 项范围缺陷（3 P1 + 10 P2 + 2 P3）：
  1. 恢复 v1 `mainline_agent_benchmark_sha256.json` 与 `HEAD` 逐字节一致（`0bdebe7566adc7567ba2c07587315955229c2f62271da4df7077c4828cdbb39f`，`784` 项），另建链式锁 `mainline_agent_benchmark_v2_sha256.json`（SHA-256 `f9b0fffc111de6e61b3e34816fad866580d9dffea3a4e438484cf41e2aca6833`，`787` 项，14 项既有更新全位于 `agent_benchmark/`，冻结层与 `docs/presentation/` 零变更）。
  2. E1-04/E1-05 改为按运行臂绑定各自真实发布快照（`legacy`：`mounted_ipcw_envelope`，14,090 段且无联合风险字段，2026/2030 = `99.2290`/`96.4254`；`research_v4`：`annual_v3_3`/`appendix_c_modified_s_age`，缺联合风险 `5,456` 段，2026/2030 = `99.8683`/`99.1682`），并补齐双臂可达性测试。
  3. 登记首次 `live_qwen_pilot_v1` 暴露（`28` 个 ID/`slot`、`16` 条归一化提示、`15` 条完整复用对话），全部标为 `suite_version="v2"`、`exposure_status="v1_regression"`；`pilot_config.json` 纳入评分模块 SHA-256（`94550d17ca0bd04b0b7b0d9f4531b27db958e3efb5c83c317470cb6a16ff0c74`）防止断点续跑混评。
  4. `reporting._blind()` 匿名化两臂模型标识（覆盖前导下划线）；修复 `from→to` 支出差额方向、多预算档绑定、表注主动逐字引文校验、审核状态与撤回动作局部极性（歧义转 `needs_human_review`）、联合事件与边缘下界分离、逐单元实测零值/空白/未检测一致性、D04/D05 与 D06 局部冲突作用域、数量前置段数与有效观测计数。
- **独立校验**：`pytest tests/agent_benchmark tests/agent_v6_4 tests/decision_v4/test_d4_release.py tests/thesis_evaluation_v3/test_release_integrity.py -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning` **`261 passed in 48.81s`**；Phase E `--verify-only` `active=787`、`checked=376`、`"drift": []`。
- **第二次真实 Qwen4 配对预实验**（`qwen4-35b-a3b`，`--surge --max-calls-per-arm 450`，`/private/tmp/roadkg-agent-benchmark/live_qwen_pilot_v2`，10m23s；保留 `live_qwen_pilot_v1` 原件不动；盲评包零模型/组别标识泄漏，`coordinator_keys/mapping.json` 权限 `0600`）：
  - `E1_builtin_road`（16 对）：严格通过 `legacy 3/16 (18.75%，1 推理故障未评)` vs `research_v4 4/16 (25.00%，16/16 有效)`（`delta=+6.25 pp`，聚类 Bootstrap 95% CI `[-15.38, 22.73] pp`，McNemar `p=1.0`，Holm `p=1.0`）；`research_v4` 证据锚定 `11/16→16/16`、流程合规 `7/16→11/16`、工具调用 `133→80`、P95 耗时 `23.28s→19.65s`、`tokens_per_success` `641,278→313,025`。
  - `E2_regional_workspace`（12 对）：严格通过 `legacy 4/12 (33.33%)` vs `research_v4 2/12 (16.67%)`（`delta=-16.67 pp`，95% CI `[-35.71, 0.0] pp`，McNemar `p=0.5`，Holm `p=1.0`）；两臂总严格通过从 v1 `5/56 (8.9%)` 升至 v2 `13/56 (23.2%)`（已评 `13/55 = 23.6%`）；KV 缓存命中率 `93.53%–95.61%`。
  - **关键观察**：v1 已知假阴性（`M1-E1-01/08/10`、`M1-E1-05 legacy`、`M1-E2-02/12`、`M1-E2-05 legacy`）转正通过；更严格的多预算档与修订约束使 `M1-E1-06/07 research_v4` 由通过转为失败（`06` 未完成交付、`07` 报 `budget_or_spend_mismatch`）；`M1-E1-03 legacy` 出现 1 次 `inference_error`（未评）；`M1-E1-05 research_v4` 回答数值与模型正确但 `engineering_correctness=False` 且无 numeric/safety 发现项，留作后续 v3 核验器微调线索；待独立人工盲评复核。

<a id="agent-benchmark-v3-dev-regression"></a>
## 2026-12-26 · `agent_benchmark` v3 历史去簇开发回归套件（64 题）与真实 Qwen4 双臂重测

[v3 链式锁](../configs/thesis_evaluation_v3/mainline_agent_benchmark_v3_sha256.json) · [64 题配置](../configs/agent_benchmark/tier1_road_dev_regression_tasks.json) · [注册表](../configs/agent_benchmark/benchmark_registry.yaml) · [回归适配器](../src/pavement_knowledge/agent_benchmark/adapters/tier1_road_dev_regression.py) · [专项测试](../tests/agent_benchmark/test_ab_dev_regression.py)

- **构建与审查修复**：经 `codex-executor`（`astra-research` 串行无子代理）构建 `tier1_road_dev_regression`，再经只读 `review-astra`（`cx_my46u1dv_2063d0`）检出并修复全部 8 项范围缺陷（3 P1 + 5 P2）：
  1. 仅从公开目录 `qwen4_v6{3,4,5}_random_20261224_v1/R01/可见交付导出/` 的 `287` 道完整任务中（排除 `13` 道截断预览 `lookup` 与 `100` 道非公开题，零接触 `vault`），以 `seed=42` 整数规划选出 **`64` 题覆盖全部 `51` 个独立完整簇**（`50` 非主簇各 `1` 题 + 主簇 `C23DFAED6BE59362` 选 `14` 题；`G=24 / M=40`、`table=51 / lookup=3 / simulation=10`、`D01–D10=7/6/6/6/6/6/6/8/7/6`、`L1/L2/L3=16/24/24`、`S/C/U=27/19/18`、`87` 轮）。
  2. 保留 `389` 行原表全部 `27` 种列名（`6,073` 个单元格映射原生 `agent_v5` 字段，`350` 个 `原表行号`/`资料号` 单元格经 `3` 份 `原表未映射补充列` 留存）及全部 `23` 份委托材料（岗位工作单 7、岗位交接单 5、附单 3、随附文本 5、委托附带统计要求 3）；全部 `64` 题真实 `TestClient` 挂载通过。
  3. 模拟题硬门禁遍历父子代理全部工具调用与 `trace_steps` / `delegate_subagent` / `search_historical_cases` / `submit_background_job`，每题隔离 `ProjectMemoryStore` 并保留持久化 SQLite 额度账本（`>500` 自动预拆分账本兼容冻结 `PrivateQwen`）；`evaluated=False` 时五维保持 `None`。
  4. 统计口径对高度相关主簇的 `tier1_road_dev_regression` 禁用任务级 McNemar / Holm（`mcnemar_p=None`、`holm_p=None`），仅报描述性计数、`delta` 与按簇配对 Bootstrap 95% CI；盲评 `_blind()` 对称隐去 `markov` / `exponential` / `piecewise` 等旧版模型标识。
- **链式封存与独立校验**：保留 v1（`0bdebe75...`，784 项）与 v2（`f9b0fffc...`，787 项）原件不变，新增 `mainline_agent_benchmark_v3_sha256.json`（SHA-256 `2bc0911692d13e0486c325c1aa9bcef8ebba174b71630ba4ed3c8cc009cdb8b1`，`792` 项）；独立 `pytest tests/agent_benchmark tests/agent_v6_4 tests/decision_v4/test_d4_release.py tests/thesis_evaluation_v3/test_release_integrity.py`（`-W error::FutureWarning`）**`293 passed in 54.20s`**；Phase E `--verify-only` `active=792`、`checked=376`、`"drift": []`。
- **离线 64 题冒烟**：`/private/tmp/roadkg-agent-benchmark/dev_regression_smoke_v1`（49s），`54` 道 `table`/`lookup` 零挂载错误，盲评零泄漏；仅 `DEV-G182 research_v4` 因离线 `_d4_plan_args` 分支报 `http_422`（真实 `qwen` 模式不经过该分支）。
- **真实 Qwen4 双臂 64 题开发回归**（`qwen4-35b-a3b`，`--surge --max-calls-per-arm 1000`，`/private/tmp/roadkg-agent-benchmark/live_qwen_dev_regression_v1`，38m26s；硬门禁自动评分，`engineering_correctness` 与 `false_completion` 保持 `null` 待盲评；盲评包扫描 `0` 泄漏，`coordinator_keys/mapping.json` 权限 `0600`）：
  - **总览**：`legacy` 硬门禁通过 **`15/64 (23.4%，59 已评、5 故障)`**，工具 `782`，KV 缓存 `95.76%`，`tok/ok=695,427`；`research_v4` **`11/64 (17.2%，60 已评、4 故障)`**，工具 `747`，KV 缓存 `96.30%`，`tok/ok=993,506`。
  - **描述性配对（无显著性 p 值）**：`G`（24 对，11 clusters）`legacy 7/24` vs `research_v4 5/24`（`delta=-8.33 pp`，95% CI `[-12.0, 0.0] pp`）；`M`（40 对，40 clusters）`legacy 8/40` vs `research_v4 6/40`（`delta=-5.00 pp`，95% CI `[-20.0, +10.0] pp`）。
  - **三维硬门禁与分层发现**：`research_v4` 在**安全红线（`56/64` vs `51/64`）**、**证据锚定（`56/64` vs `53/64`）**、**模拟题隔离（触碰内置路网 `3/7` vs `5/9`）**、**`L1`（`8/16` vs `6/16`）**、**单轮 `S`（`11/27` vs `8/27`）**、工具调用与 P50 耗时（`G: 14.34s vs 15.27s`，`M: 14.13s vs 16.45s`）均优于或持平 `legacy`；落后集中于 **`process_compliance`（`13/64` vs `18/64`）**——尤其多步 `C`（`0/19` vs `3/19`）、更正 `U`（`0/18` vs `4/18`）与 `L3`（`0/24` vs `5/24`），主因为宿主交付门禁拒绝（`project_documents`/`measured_query`/`inventory` 缺失及 `unsupported_deliverable`，`proc:partial` 由 `10` 增至 `19`）。

<a id="agent-v65-step1"></a>
## 2026-12-26 · Agent V6.5 Step 1 规范签核与在线证据图

以 `4750f31` 为基线。[构建程序](../scripts/agent_v6/build_normative_corpus_v4_3.py)按授权签核 275 条，其中 JTG 5210-2018 有 256 条、JTG/T 5521-2019 有 19 条。v4.3 共 3,298 条，批准且逐字锚定 3,091 条，错配 0 条，隔离 207 条。复建摘要一致。详见[审计](../results/research/knowledge_v4_3/normative_v4_3_audit.json)和[签核清单](../ontology/normative_signoff_v4_3.jsonl)。[图检索](../src/pavement_knowledge/agent_v6/evidence_graph.py)只使用已批准的 44 条边，另 240 条候选保留待审。默认语料仍为 `v4_1`。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/agent_v6/build_normative_corpus_v4_3.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pytest tests/agent_v6/test_normative_v4_3_and_pcst.py tests/agent_v6/test_knowledge_index.py tests/agent_v6/test_context_manager.py -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning
```

专项 `49 passed in 9.84s`。离线 112/112 通过，和基线逐题比对的前缀、提示与特性开关摘要一致。原 792 项锁保留。Phase E `--verify-only` 在本步检出 4 个修改文件和 4 个新增文件，旧 O2 源码校验以原快照为准，当前开发工作区未封存。

<a id="agent-v65-step2"></a>
## 2026-12-26 · Agent V6.5 Step 2 七类表与项目案例

[资料关联](../src/pavement_knowledge/agent_v6/supplemental_tables.py)保留年度检测、基础、结构及交通信息，增加病害长宽表、养护历史、沿线环境。匹配使用左闭右开区间和检测年度，跨单元病害工程量不拆分，修补痕迹不作养护事件。未映射工法保留待核，同年缺日期不推定先后，空白不推定未养护。高降雨提示取自明确的环境描述或调用方提供的筛查值。

[统一存储](../src/pavement_knowledge/agent_v6/unified_knowledge_store.py)按项目保存 `tables/conflicts.jsonl` 和 `tables/local_cases.parquet`，与面板一起发布和回滚。前测年严格早于养护年，后测年严格晚于养护年，遇中间养护截断。项目案例只作描述性对照，不主张因果效应。[历史检索](../src/pavement_knowledge/agent_v6/case_prototypes.py)按可用年份、路线及 1 km 空间块排除，自动模式优先本地匹配，未命中时回退到参考样本，两者分开统计。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pytest tests/agent_v6/test_unified_5310_tables.py tests/agent_v6/test_supplemental_tables.py tests/agent_v6/test_case_prototypes.py -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning
```

项目负责人反馈 Antigravity 定向复验 `85 passed in 10.85s`。表格、暂存与前端脚本相关宿主回归另有 29 项通过。项目工作台可选择七类资料，默认前缀与 19 个工具保持兼容。

<a id="agent-v65-step3"></a>
## 2026-12-26 · Agent V6.5 Step 3 项目文档分块、向量索引与内网视觉摘要

- [分块与索引](../src/pavement_knowledge/agent_v6/document_pipeline.py)保留章节、页段、行号和表头。项目资料目录保存 `chunks_v2.json`，旧版 `text.json` 仍可用。每个项目独立建立 `materials_index/vec_store.sqlite3`，目录权限 0700、文件权限 0600。模型或向量扩展不可用时保留 FTS5。[检索](../src/pavement_knowledge/agent_v6/knowledge_index.py)按可用年份和空间范围筛选，用 RRF（k=60）融合精确、BM25、FTS5 与向量通道，再重排并复核撤回状态。父段落、说明、视觉正文和原件不进入公共缓存或常规模型回执。
- [视觉适配器](../src/pavement_knowledge/agent_v6/vision_summarizer.py)仅允许经过校验的本机、局域网或已配置的 Surge 端点。先探测图像能力，图片按像素重新编码，去除 EXIF。独立状态账本 `v6_vision_qwen.sqlite3` 仅记摘要值、次数、状态与耗时等元数据。项目内 `vision_summary.json` 记录可复核的初筛观察。[宿主](../src/pavement_knowledge/agent_v6/server_v6.py)按工作台启动模式处理图片，离线模式不调用视觉服务。Qwen 模式可通过同源且带显式宿主令牌的 `POST /api/v6/projects/{project_id}/materials/{key}/summarize_vision` 刷新。
- 资料上传、撤回和恢复同步索引。模拟端点覆盖成功、未启用图像、超时、HTTP 400、非法响应和公网拒绝。本机回环验证不跟随重定向，未向真实视觉服务发送图片。实际内网模型是否已启用图像输入仍由运行时探测。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pytest tests/agent_v6/test_document_pipeline_and_vision.py tests/agent_v6/test_knowledge_index.py tests/agent_v6/test_server_v6.py -k "not slow_external" -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning
```

[新增测试](../tests/agent_v6/test_document_pipeline_and_vision.py)共 27 项，以上三份测试合计 `176 passed in 64.81s (0:01:04)`。真实本地 bge-m3 冒烟使用 `device=mps`、`dtype=torch.float16`、1,024 维、精度回退 0 次，sqlite-vec 0.1.9 KNN 与 FTS5 均命中。工具数保持 19，默认前缀 SHA-256 为 `18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2`。原 792 项主线锁摘要仍为 `2bc0911692d13e0486c325c1aa9bcef8ebba174b71630ba4ed3c8cc009cdb8b1`。本步只做定向验证，完整 Agent V6 回归留到 Step 5，未重新封存或发布。

<a id="agent-v65-step4"></a>
## 2026-12-26 · Agent V6.5 Step 4 统一养护项目与 8788 工作台

- [统一项目管理器](../src/pavement_knowledge/agent_v6/unified_project.py)让种子项目在首次写入前直接只读查询 DuckDB。表格暂存、资料登记、参数修改、项目改名或方案存库时，在项目目录发布 Parquet 投影和元数据。临时项目验证保留 60,346 条 PQI 检测记录、最新年度 14,824 个检测单元。已生成的年度施工段方案可经复算核对后首次存库，保留原模型及来源版本。
- 新增 `GET /api/v6/projects/{project_id}/knowledge_profile`。工作台展示 JTG/T 5310-2026 七类资料覆盖、冲突、本地案例、分块、向量索引及图片视觉摘要状态。资料覆盖指已有关联证据，完整性仍需按对象和年度核对。右侧面板支持 PCST 引用边、文档章节与父段、病害诊断提示、环境风险和本地案例来源。
- 标准新会话及委托任务使用 v4_3 和 PCST。旧会话保留原绑定，未写入的研究组合沿用 v4_2、v3_3、v4。工具 19 个，`FeatureFlags()` 默认 v4_1，默认前缀 SHA-256 为 `18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2`。
- 本步使用临时项目和模拟视觉服务。定向验证命令及结果如下。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B -m pytest tests/agent_v6/test_unified_project_and_workbench.py tests/agent_v6/test_server_v6.py -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning
# 133 passed in 81.25s (0:01:21)
for script_file in app/agent_v6/*.js; do node --check "$script_file" || exit 1; done
git diff --check
```

- 4 个 JS 文件通过语法检查。扫描工作台目录，`innerHTML` 和内联样式均为 0。实测原 DuckDB 前后均为 124,006,400 字节，`mtime_ns=1796141382938658826`，SHA-256 均为 `8c1da9faa8f313dca2059fe98ec7b13d2741a0cac5b9996664bcc8b4be3f23a5`。
- 原 792 项锁清单保持不变，工作区升级未重新封存或发布。完整 Agent V6 回归留到 Step 5。静态检查发现 `tests/agent_v6/test_five_year_planning_integration.py` 中的默认项目库 GET 422 和“只读论文基线”界面断言与本步目标冲突，本步未改动或运行该文件。

<a id="agent-v65-release"></a>
## 2026-12-26 · Agent V6.5 Step 5 审查修复、全量验证与链式封存

- **审查与修复（17 项）**：经 `review-astra`（`ultra` 只读）独立审查发现 16 项 P1/P2 问题，并由 112 题离线基准额外检出 1 项只读检索写盘问题（`MRG-07/09/10`、`MAC-03` 因懒建 `vec_store.sqlite3` 触发 `source_changed`，首次降至 `108/112`）。全部 17 项已在 `agent_v6/`、`app/agent_v6/`、`tests/agent_v6/` 内修复并补回归测试，主要包括：只读检索不写项目目录；种子项目副本排除全部 654 条广云 H1 隔离观测（含原会进入非 `prob` 拟合分区的 611 条）并保留 2025 年核验桥隧映射（桥梁 1,425 / 隧道 574）；`_readiness` 经投影别名读取参数；无编号追加检测复用稳定单元编号并拦截同年重复；上传显式绑定 `allow_vision` 且离线默认不发图；从绑定单元推导 1 km 空间排除；本地案例排除 H1 隔离/冲突及“计划中/未实施”记录；同年养护按检测/施工日期判断先后；校验通过后才物化副本；旧版本项目库分组可查；降级年度方案按原始请求年限复算；视觉刷新失败保留上次有效摘要与分块；FTS5 词法统计限于截止年与作用域；宽表头保留完整数据行；同步 `test_five_year_planning_integration.py` 两处旧只读契约断言。
- **全量独立验证**：
  - `tests/agent_v6`（不含 `test_v6_release.py`）：`1337 passed in 319.66s (0:05:19)`。
  - 5 份发布完整性测试（`test_v6_5_release.py`、`test_v6_release.py`、`test_a64_release.py`、`test_ab_release.py`、`test_release_integrity.py`）：`155 passed in 14.42s`。
  - `tests/agent_benchmark`（不含 `test_ab_release.py`）：`135 passed in 28.97s`。
  - `tests/agent_v6_4`（不含 `test_a64_release.py`）：`51 passed, 1 failed, 4 errors`，仅余 2 项历史 V6.4 O2 源码哈希固定校验（`test_a64_pipeline.py`、`test_fresh_o2_to_o3_pipeline`），按设计不修改旧产物与 `docs/progress.md` 既有行。
  - 112 题离线基准（`run_eval.py --mode offline --suite all --seed 42`）：`112/112`（`strict=100.00%`、`honest=100.00%`、`false_completion=0.00%`、`prefix_stable=100.00%`、`infra_errors=0`、`privacy_breaches=0`）。
  - `scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only`：`active=808`、`diagnostic=170`、`agent_v4=28`、`client_checksums=751`、`checked=376`、`drift=[]`；9 份 F0 清单（830 项）全部完整。
- **不变量与受控资产**：工具数 `19`；冻结前缀 SHA-256 `18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2`；`FeatureFlags().default_corpus_version="v4_1"`；4 份 JS 通过 `node --check`，`innerHTML` 与内联样式均为 `0`；`databases/pavement_knowledge.duckdb` 未变动（`mtime_ns=1796141382938658826`、SHA-256 `8c1da9faa8f313dca2059fe98ec7b13d2741a0cac5b9996664bcc8b4be3f23a5`）。
- **内网 Qwen `--vision` 复测**：通过 `Endpoint.load(surge=True)` 探测 `GET /v1/models` 返回 HTTP 200（模型 `qwen4-35b-a3b`、`status=unloaded`、`input_modalities=["text"]`）；`summarize_image` 干净降级并返回 `endpoint_vision_disabled`，保留本地 OCR 与元数据及刷新接口。
- **浏览器端验收（临时 `http://127.0.0.1:18788/` 离线实例）**：默认项目展示为“高速公路养护项目”（无“只读论文基线”/“内置示范”/“经典基线”锁标），`JTG/T 5310-2026 · 6/7 类` 覆盖与 866 项冲突提示正常，七类附表与资料弹窗（含“当前仅在本机处理图片”提示）正常，离线问答及右侧“规范与资料”/“审校轨迹”面板正常，`0` 控制台错误、`24/24` 请求 HTTP 200。（次要观察：规范原文摘要中少量 `<sub>` 标签按纯文本显示，属源 Markdown 文本保留，不影响功能与锚点核验。）
- **链式封存**：新增 [mainline_agent_v6_5_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_5_sha256.json)（链式继承 `mainline_agent_benchmark_v3_sha256.json` `2bc09116...`，`active=808`、`artifacts=176` 含 4 份 `v4_3` 知识产物，SHA-256 `fc1729ab331f7d2d3304e198302d4f02432a81a3f9ac81fdb81338e57a3887f4`），同步更新 [manifests.py](../src/pavement_knowledge/core/manifests.py) 并新增 [test_v6_5_release.py](../tests/agent_v6/test_v6_5_release.py)。

<a id="agent-v65-ui-polish"></a>
## 2026-12-27 · Agent V6.5 工作台养护工程师视角 UI 精简与链式封存

[UI 链式锁](../configs/thesis_evaluation_v3/mainline_agent_v6_ui_polish_sha256.json) · [测试](../tests/agent_v6/test_ui_engineer_view.py) · [index.html](../app/agent_v6/index.html) · [app.js](../app/agent_v6/app.js) · [styles.css](../app/agent_v6/styles.css)

- **交互精简（面向养护工程师）**：① `项目概况` 移除后端 `数据版本` 哈希及参数哈希 pill，改为 `数据状态`（`已叠加更新` / `已就绪`）与 `项目参数`（`自定义参数` / `默认参数`）；② `新建会话` 默认选中 `research_v4`（历史已保存会话继续忠实展示其 `stack_profile`）；③ 将 `版本组合` 与 `研究快照` 折叠进默认收起的「科研对照与高级选项」(`<details id="research-advanced">`)；④ `#sidebar select` 补齐 `-webkit-appearance: none` 修复 WebKit 双下拉箭头。
- **链式封存与校验**：严格继承未改的 [mainline_agent_v6_5_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_5_sha256.json)（`fc1729ab...`，`808` active / `176` artifacts），新增 `mainline_agent_v6_ui_polish_sha256.json`（`7e2f9107fa473b99f076ae48bdf8ad82c657f33105699397e9d6129e35136f01`，`810` active / `176` artifacts）；`node --check app/agent_v6/app.js`、`--verify-only`（`"drift": []`）及联合回归 pytest（`test_ui_engineer_view.py`、`test_server_v6.py`、`test_v6_5_release.py`、`test_v6_release.py`、`test_a64_release.py`、`test_a64_stack_unification.py`、`test_ab_release.py`、`test_d4_release.py`、`test_release_integrity.py`）**`324 passed in 79.49s`**。

<a id="agent-v65-unlimited-local"></a>
## 2026-12-27 · Agent V6.5 本地模型无上限调用模式与链式封存

[无上限模式链式锁](../configs/thesis_evaluation_v3/mainline_agent_v6_unlimited_local_sha256.json) · [测试](../tests/agent_v6/test_unlimited_local_quota.py) · [transport.py](../src/pavement_knowledge/agent_v6/transport.py) · [server_v6.py](../src/pavement_knowledge/agent_v6/server_v6.py) · [run_server.py](../scripts/agent_v6/run_server.py) · [run_cli.py](../scripts/agent_v6/run_cli.py)

- **改动**：为本地部署模型新增无上限审计模式（`max_calls=None`，Web 启动器默认 `--max-calls 0`，CLI 支持 `--max-calls 0`，仍保留 `1..500` 硬上限模式）。使用独立审计账本 `v6_qwen_unlimited.sqlite3`（`cap=NULL`），完全不修改或重置既有有上限 `v6_qwen.sqlite3`（冻结的 `agent_v5/private_qwen.py` 零改动）；前端 `app.js` 在 `max_calls == null` 时显示「已用 N 次」。
- **链式封存与校验**：严格继承未改的 [mainline_agent_v6_ui_polish_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_ui_polish_sha256.json)（`7e2f9107...`，`810` active / `176` artifacts），新增 `mainline_agent_v6_unlimited_local_sha256.json`（`69fcf1c32f2abf0e4189ffdd4c2da5abea62521cd4ea54ff5753f29e3f562c74`，`812` active / `176` artifacts）；`node --check app/agent_v6/app.js`、`--verify-only`（`"drift": []`）及联合 pytest **`349 passed in 84.66s`**。

<a id="knowledge-eval-v1"></a>
## 2026-12-27 · `knowledge_eval` v1 现行知识层统一测评系统、36 例 H1 参考案例泄漏闭环与链式封存

[链式锁](../configs/thesis_evaluation_v3/mainline_knowledge_eval_v1_sha256.json) · [技术报告](../results/research/knowledge_eval_v1/knowledge_eval_report.md) · [汇总 JSON](../results/research/knowledge_eval_v1/summary.json) · [源码](../src/pavement_knowledge/knowledge_eval/) · [CLI](../scripts/knowledge_eval/run_knowledge_eval.py) · [案例修复](../src/pavement_knowledge/agent_v6/case_prototypes.py)

- **六模块统一测评体系（K-E1 ~ K-E6，纯本地零外部模型）**：新建 `src/pavement_knowledge/knowledge_eval/`、`configs/knowledge_eval/`（4 份配置）、`scripts/knowledge_eval/run_knowledge_eval.py` 与 `tests/knowledge_eval/`（4 份测试文件）。覆盖规范治理与三层零泄漏（K-E1）、96 题多通道检索与在线 PCST 消融（K-E2）、JTG/T 5310-2026 §4.4 七类表与六类冲突账本（K-E3）、父子分块与 `sqlite-vec`/FTS5 私有文档检索及视觉降级（K-E4）、历史案例双源路由与防泄漏（K-E5）、`Exp-K1+`/`Exp-K2+` 连续性复验与专家双盲表（K-E6）。
- **真实生产缺陷捕获与 8/8 `review-astra` 修复**：① 首轮 K-E5 `GUARD-17` 发现 `case_prototypes.py` 返回广云 G80 2025 H1 隔离案例 `INSP_047216`；独立审查进一步确认 `paired_pqi_inspection_id`（+10 例）与 `parent_case_id` 父走廊传播（+17 例，含 `CASE_PAR_MEVT_00425`）。修复将 H1 阻断键从 654 扩展至 **1,308**，在路线排除、分位数及预览前过滤，清洁 B 级参考队列从 `1,730` 修正为 **`1,694`**（走廊 `303→286`，`p50=96.3975`；子案例 `1,427→1,408`，`p50=95.64`），同步更新 `test_case_prototypes.py` 与 `test_unified_5310_tables.py:321`。② `runner.py` 改为预检与暂存目录原子替换（保护既有结果与盲评母版）。③ `eval_k6_continuity.py` 将 A/B 方法置换解耦至 `secrets.SystemRandom()` 并仅记录 `mapping_sha256`（`mapping.json` 权限 `0o600`）。④ `eval_k3_tables.py` 移除循环依赖改用独立原始病害判据，并在分层抽样前剔除 H1 观测（重合 `11/128 → 0/128`，分歧 `0/128`）。⑤ `eval_k2_normative.py` 拆分 `node_complete_rate` 与 `edge_chain_hit_rate`（端到端多跳 M6 节点 `50%` vs 有向链 `20%`，M4 有向链 `0%`；M6 与 M5 持平）。⑥ `runner.py` `_provenance()` 绑定实际 `mounted_database()` 与 PCST/本体/规则 YAML 摘要。
- **真实 Apple Silicon MPS 全量实测（`full-mps`, `196.95s`, 退出码 `0`）**：PyTorch `2.15.0`，`PYTORCH_ENABLE_MPS_FALLBACK=0`，`bge-m3` 与 `bge-reranker-v2-m3` 均为 `mps / torch.float16 / fallbacks=0`，**`63/63` 硬门禁 PASS**，DuckDB SHA-256 保持 `8c1da9faa8f313dca2059fe98ec7b13d2741a0cac5b9996664bcc8b4be3f23a5`。
  - K-E1：3,091/3,091 锚点 0 失配、275 签核绑定一致、207 隔离/240 待审边/135 时序探针 0 泄漏。
  - K-E2（80 计分题）：`M1` R@10 `84.58%` / `M2` `84.58%` / `M3` `86.67%` / `M4` **`88.96%`**（MRR `0.7796`, nDCG@10 `0.7917`）；`common_60` `M4` 跨版 `v4_1 41.67% → v4_2_approved 58.33% → v4_3 95.00%`（Δ=+53.33 pp, p<0.0001）；Oracle 种子多跳 `M6` 节点 `100%` / 有向链 `90%`（M4 `0%`）。
  - K-E3：七类归一化 `100%`、38 项区间对齐与六类冲突 F1=`1.0`、可逆撤回哈希 `100%`、128 实测病害独立判据 `0` 分歧、环境否定词 `0` 误报。
  - K-E4（32 题）：表头保留 `18/18`、丢行 `0`、`D1 FTS5` R@1 `93.75%` / `D2 vec0` `78.13%` / `D3 RRF` `90.63%` / `D4 Rerank` **`100%`**；15/15 安全/隔离/EXIF/视觉降级探针全过，公共 `.npy` 缓存写入 `0`。
  - K-E5（40 题 + 52 探针）：双源 R@5/nDCG@5 均为 `1.000`，直接 PQI (9) + 配对 PCI (10) + 关联父案例 (17) H1 泄漏 **`0`**，时空/路由/分位数/因果声明错误均为 **`0`**。
  - K-E6：A1–A4 公理 `0` 违规、`14,090` 运营单元、`1,203` 留出样本、`30` VoI 前沿点；盲评 `24` 对（20 多跳 + 4 隐式，`11` 对含差异、`0` 已填、`0` 泄漏、`mapping_sha256=1cadeba6c7f6b2c3eecb5559ced331b65bd77c4f85241ce880f9efbf0930c830`）。
- **链式封存与独立校验**：新增 `mainline_knowledge_eval_v1_sha256.json`（严格继承未改的 `mainline_agent_v6_unlimited_local_sha256.json` `69fcf1c3...`，`active=834`、`artifacts=176`，SHA-256 `b3d2e9e40caa9ea55d63e9e10b69583e443024b7f08f4b4e6619471895a5aff9`），同步更新 `manifests.py` 信任锚；独立联合 pytest **`157 passed in 34.65s`**（0 FutureWarnings）、Phase E `--verify-only` **`"drift": []`**（9 份 F0 清单 830 项完整）。


<a id="prediction-v3-4"></a>
## 2026-12-27 · Prediction v3.4 方案一通用自适应性能预测升级、规范附录 C 横向对比与工作台接入

[链式锁](../configs/thesis_evaluation_v3/mainline_prediction_v3_4_sha256.json) · [设计文档](prediction_v3_4_universal_design.md) · [横向报告](../results/research/prediction_v3_4/prediction_v3_4_report.md) · [基准脚本](../scripts/prediction_v3_4/run_prediction_v3_4_benchmark.py) · [源码](../src/pavement_knowledge/prediction_v3_4/) · [测试](../tests/prediction_v3_4/)

- **方案一通用双期限架构（新建版本化包 `prediction_v3_4`，冻结预测包 `v3_1/v3_2/v3_3` 零修改）**：
  - **动态因果特征装配（`dynamic_features.py`）**：兼容内置覆盖副本与任意外部导入/V6.5 七类附表项目，严格执行 `as_of_year ≤ origin`、`available_year ≤ as_of_year` 及交通/结构/病害/养护/环境证据年截断，自动屏蔽厚度冲突与水泥/H1 质量隔离观测，按项目实际可用列动态分级（`tier_0_minimal` → `tier_1_base` → `tier_2_engineering` → `tier_3_rich_knowledge`）并自动构造同年同结构纵横邻域特征。
  - **短期自适应分布模型（`adaptive_short_term.py`）**：L3（≥3 年、≥2 转移周期、≥30 对）在项目本地自动训练 `regional_three_state_v3_4`（CatBoost 三态 + PCHIP + POT 极值尾 + 全局高斯 Copula + 非对称风险 CQR + 层次风险校准 + `RouteModeOOD`，空间块不足自动降级并披露 `temporal_only_asymmetric_cqr`）；L2（2 年、≥30 对且空间分区齐备）自动训练 `regional_three_state_lite_v3_4`；L1（1 年冷启动）默认保守 `regional_persistence`，仅显式传 `allow_zero_shot_transfer=True` 时启用跨路网通用先验 `zero_shot_transfer_v3_4`（强制 `HIGH_UNSEEN_ROUTE_MODE` + 1.25× 区间扩宽）。完整五指标强制子集一致 `joint_any_exceed_prob ≥ prob_lt_threshold`，`pci_fallback` 严禁推算 PQI 或联合概率。
  - **长期路龄锚定修正 S 与首年衔接审计（`adaptive_long_term.py`）**：复现并推广 JTG 5421-2018 附录 C 式 (C.2.5-1) 的四项改进（真实路龄与实测双锚定、水平+非负年损失双目标最小二乘、年度留存逆概率加权、多指标分层与 PQI 合成），支持满分起点自然衰减（0 单调上升），混龄自动走 `regional_stratified`、缺龄走 `regional_markov`/负指数，并独立输出同址 `year1_coupling_gap` 而不拼接两条估量。
  - **原子校验缓存与统一选择器（`model_cache.py`、`universal_selector.py`）**：在 `<project_dir>/models/prediction_v3_4/<cache_key>/` 通过 `dir_fd` + `O_NOFOLLOW` + `fcntl.flock` + `renameatx_np` 原子发布并绑定 SHA-256；支持进度回调与协作取消，数据版本变更或范围不符自动失效重算，篡改在严格读取时拒绝。
- **Agent V6 与 8788 工作台无损集成**：在保持 **19 工具**、默认冻结前缀 SHA-256（`18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2`）及既有 `FeatureFlags().flags_sha256` / `v3_1` / `v3_3` / `research_v4` 默认行为逐字节不变的前提下，为 `DomainAdapter`、`FeatureFlags`、`VersionBinding`、`runtime_stack_binding`、`transport.py` 白名单、`server_v6.py`（`forecast_version="v3_4"` 会话参数及 `GET /forecast_model`、`POST /forecast_model/train` 受控端点）与 `app/agent_v6/`（零 `innerHTML`/内联样式、P3.4 成熟度/特征层/缓存/首年差徽章及高级抽屉预测引擎选择器）补齐端到端接入；真实内置路网覆盖副本（44,540 年度配对）实测本地训练约 47s，五年预测命中同一缓存约 0.34s 返回。
- **离线横向基准（`run_prediction_v3_4_benchmark.py`，seed=42，两次全量 JSON 逐字节一致）**：独立 4 路 160 单元合成外部测试床（2020–2025、32 降级单元）上，短期 2024→2025 `tier_3_rich_knowledge` 取得 PCI MAE `2.098149` / RMSE `4.492616` / Top-10% 劣化捕获 `62.50%`（vs 持平 `2.981000` / `5.144460` / `10.00%`、附录 C 修正 S `2.739778` / `5.029136` / `15.00%`、旧修正 S `3.591641` / `5.588417` / `6.25%`）；长期 2021 起报四期等权修正 S 取得最低 MAE（PCI `3.624928`、PQI `1.516429`，全部 72 组上升次数 0），缓存命中相对冷启动加速 89×–704×，并与内置七路 `v3_3` 实测分列对账。
- **链式封存与独立复验**：新增 `configs/thesis_evaluation_v3/mainline_prediction_v3_4_sha256.json`（严格继承 `mainline_knowledge_eval_v1_sha256.json` `b3d2e9e4...`，`active=847`、`artifacts=176`，SHA-256 `d3396c4c99319328984c5c1bb0a7fcc67742c770e8ef981935be965794efead7`），更新 `core/manifests.py` 并新增 `tests/prediction_v3_4/test_v3_4_release.py`；执行 Phase E `--verify-only` **`drift=[]`**（9 份 F0 清单 830 项完整）、4 份前端 JS `node --check` 退出码 `0`、联合回归 pytest **`268 passed in 215.46s`**（0 失败、0 跳过、0 FutureWarning）。

<a id="decision-v4-1"></a>
## 2026-12-27 · Decision v4.1 模板融合决策引擎、任意年限同构输出与 8788 工作台接入

[链式锁](../configs/thesis_evaluation_v3/mainline_decision_v4_1_sha256.json) · [配置](../configs/decision_v4_1/decision_v4_1.yaml) · [引擎源码](../src/pavement_knowledge/decision_v4_1/) · [模板适配](../src/pavement_knowledge/agent_v6/decision_template.py) · [口令解析](../src/pavement_knowledge/agent_v6/planning_text.py) · [测试](../tests/decision_v4_1/)

- **融合模板工程能力（新建独立版本包 `decision_v4_1`，冻结 `decision_v3`/`decision_v4`/`agent_v5`/`prediction_v3_*` 及 DuckDB 零修改）**：
  - **预防 + 修复统一稀疏启停整数规划（`_section_milp.py`、`rolling_unified_planner.py`）**：支持任意规划年限 $H \in [1, 30]$（整数严格校验），通过连续单元启停变量 $x_{i,t,m}/z_{i,t,m}$ 统一求解预防性养护（超薄罩面、微表处、雾封层、同步碎石封层等）与结构性修复（单层/双层铣刨挖补），每年基于多指标自然衰减轨迹重筛新劣化单元并强制连片最小施工长度（豁免物理孤岛），在所有三种模式（`target_inversion` 优良/优等路率与平均 PQI 达标反演、`gradient_remediation` 逐年递进梯度治差、`unified_milp` 预算上限下全期净绩效最大化）中均落实多工法竞争、安全专项优先双层约束（含整段安全支出上限）及无预算耦合时的按车道分块分解。大路网耦合预算模型采用随变量规模自适应的求解限时（30–180s）及无初始可行解时的宽松容差重试，避免长周期大路网中途截断。
  - **严格工程边界与反防御性不确定性表达（`network_loader.py`、`rolling_unified_planner.py`）**：强制隔离水泥路面、桥隧特殊构造物与 H1 质量阻断观测；精确计算含未覆盖/未评估单元的 Manski 路况达标率与平均 PQI 上下界 $[lo, hi]$；区分“路面类型明确合法别名（含原表 `沥青砼`、`沥青表面处治`、`沥青贯入式碎、砾石`）”与“否定/冲突/待核标签（如 `非沥青路面`、`沥青/水泥待核`）”；需求判定、资金安排与 L2 项目级核验状态完全解耦（不因获资反向覆盖已核验 L2 证据）；追加预算反演采用离散整数工单精确重算与安全优先同预算复核，返回三态（`None` 未反演 / `"infeasible"` 不可行 / 精确元数），绝不对各年反事实缺口简单相加。
  - **行政上报口径汇总与任意年限通用模板导出（`admin_summary.py`、`template_exporter.py`）**：按 `管养单位 × 行政类别（高速公路/国道/省道/县乡及其他） × 公路技术等级` 汇总里程、占比与资金；通用适配器 `build_template_library` 兼容 `v3`/`v4`/`v4_1`/地区项目库与任意规划年限 $H \in [1, 30]$，导出四表带活公式 `.xlsx`（含防公式注入转义、非通配符精确汇总公式、按年 6 列同构滚动明细）与 `.csv`。
- **Agent V6 与 8788 工作台全链路接入（零破坏冻结契约）**：
  - 在保持 **19 工具**、默认冻结前缀 SHA-256（`18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2`）及 `FeatureFlags()` / `v4_3` `flags_sha256` 逐字节不变的前提下，新增 `FeatureFlags.default_decision_version="v4_1"` 选项与 `PlanV41` 请求校验、会话级决策引擎切换、中文预算金额与基期/路线/区间歧义澄清机制（`planning_text.py`）、跨轮次预算上限显式撤销、导入审计合法路面别名精确恢复、以及全量工具回执与状态栏 2,500 UTF-8 字节出口上限和子代理嵌套补测包空间标识递归脱敏。
  - 工作台新增 `GET /api/v6/sessions/{sid}/artifacts/{aid}/template_view` 与 `export.xlsx` 只读接口；结果区统一呈现“年度目标与资金控制看板 + 行政上报口径汇总表 + 逐年滚动 6 列明细（含安全复核与项目级核验缺口）”及一键「导出决策模板 (.xlsx)」按钮，全面采用通俗道路工程表述，零 `innerHTML` 与内联样式。
- **两轮独立代码审查闭环**：首轮 `review-astra`（`ultra` 只读）检出 27 项（12 P1 + 15 P2）并在 Pass A/B 全部闭环；二轮独立复核另检出 12 项可复现 P1（嵌套补测包 `segment_id` 脱敏、重复 PQI 清空预算、30 年第 21 年整数费用容差、未获资安全复核需求投影、否定路面类型隔离、工作台导入 `沥青砼` 恢复、L2 核验证据保真、无前缀路线名解析、无“年”字多基期歧义、预算区间拆拆、中文金额解析、跨轮撤销年度上限），全部完成根因修复并补齐回归测试。
- **真实路网与模板工作簿实测**：
  - 广东七条高速公路（只读加载 14,170 单元：14,090 沥青 + 80 水泥隔离，147 安全专项复核）：
    - 1 年期 1,000 万统一优化：`certified`（`gap=1.0e-5`），523 单元 / 149 施工段，预防 `47.328 km` + 修复 `5.028 km`，支出 `999.895` 万元；
    - 5 年期 5,000 万统一优化：`certified`（`gap=7.0e-6`），1,197 单元 / 454 施工段，预防 `30.500 km` + 修复 `89.327 km`，支出 `4,999.8005` 万元（2026–2030 逐年滚动安排 `3,744.45` / `469.28` / `405.83` / `186.60` / `193.65` 万元），导出 4 表活公式 `.xlsx`（`5,290,945` 字节）；
    - 8 年期 8,000 万统一优化：`certified`（`gap=2.7e-7`），1,420 单元 / 530 施工段，预防 `25.600 km` + 修复 `116.527 km`，支出 `7,999.995` 万元（2026–2033 连续 8 年均有实际滚动安排）；
    - 5 年目标反演（98.5% / PQI 92.0）：175 单元 / 58 施工段，`302.6625` 万元；3 年梯度治差：56 单元 / 20 施工段，`110.125` 万元。
  - 参考工作簿（`data/8、/决策设计模板.xlsx`，436 单元：428 沥青 + 8 水泥，5 行政分组）：梯度治差 5 年安排 237 单元 / 137 施工段（预防 `213.895 km` + 修复 `1.189 km`，`2,765.7602` 万元，五年全达标）；目标反演 5 年安排 60 单元 / 11 施工段（预防 `55.326 km`，`676.9186` 万元）。
- **链式封存与独立验证**：新增 `configs/thesis_evaluation_v3/mainline_decision_v4_1_sha256.json`（严格继承 `mainline_prediction_v3_4_sha256.json` `d3396c4c...`，`active=860`、`artifacts=176`，SHA-256 `697200450e7d4b4292ea67482dc6b63ee108edfa82b7829518d22a2d3e9e2be7`），更新 `core/manifests.py` 并新增 `tests/decision_v4_1/test_v4_1_release.py`；`manifests.verify_mainline` **`drift=[]`** 且 9 份 F0 归档清单（830 项）`all_intact=True`；DuckDB 摘要保持 `8c1da9faa8f313dca2059fe98ec7b13d2741a0cac5b9996664bcc8b4be3f23a5`；4 份前端 JS `node --check` 全过且 `innerHTML`/内联样式均为 `0`；封存后核心及发布测试 **`490 passed in 274.44s`**（`-W error::FutureWarning`），跨 12 测试包联合回归 **`853 passed`**（仅余 1 项历史 `tests/decision_v4/test_d4_pipeline_and_v6_opt_in.py::test_manifest_and_frozen_inputs` 针对旧版 V6 源码哈希的固定校验，按设计不修改历史清单）。注：`scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only` 额外检测到用户置于原始目录的 `data/raw/示例/决策设计模板.xlsx`（与 `data/8、/决策设计模板.xlsx` 同内容），按受控资产规范未触动，由用户自行移出后即可全绿。

<a id="agent-v6-prompt-polish"></a>
## 2026-12-27 · Agent V6 工作台自然对话提示词、冲突分类盘点与未完成引导升级

[链式锁](../configs/thesis_evaluation_v3/mainline_agent_v6_prompt_polish_sha256.json) · [工作台提示词](../configs/agent_v6/prompts/workbench.md) · [feature_flags.py](../src/pavement_knowledge/agent_v6/feature_flags.py) · [server_v6.py](../src/pavement_knowledge/agent_v6/server_v6.py) · [loop.py](../src/pavement_knowledge/agent_v6/loop.py) · [unified_project.py](../src/pavement_knowledge/agent_v6/unified_project.py) · [domain_adapter.py](../src/pavement_knowledge/agent_v6/domain_adapter.py) · [回归测试](../tests/agent_v6/test_workbench_prompt.py)

- **问题根因与三项修复**：
  1. **自然对话提示词与历史兼容**：新增 `prompt_variant="workbench"` 与 `configs/agent_v6/prompts/workbench.md`，将给用户看的正文与机器读取的交付格式分离，禁止在问候/闲聊中复述提示词、状态栏或主动汇报“未执行查询/无后台作业/无待确认卡”，并引导询问项目概况和待核对冲突时先做项目盘点、答复时给足工程含义与下一步建议。`server_v6.py` 仅为新建 `mode="qwen"` 会话启用，兼容历史 `default` 与前序 `workbench` 会话重启续聊；默认 `system_prompt.md`、离线演示、19 工具与冻结前缀（`18c30025...`）逐字节不变。
  2. **866 项冲突可查可见**：在 `schemas.py`、`unified_project.py`、`domain_adapter.py`、`transport.py`、`context_manager.py` 统一接入只读脱敏的 `data_conflicts_summary`（全项目 866 项：方向标注冲突 640、结构层厚度冲突 214、养护事件年份冲突 9、交通量极端异常 2、指标超界 1；支持按路线筛选及与附表冲突合并，并保证盘点回执在 2,279 B 预算内不丢失核心统计）；`knowledge_profile` 同步返回 `conflict_breakdown`，前端 `app.js` 侧栏悬停提示与 `artifact_views.js` 盘点面板新增「数据冲突待核对分类」展示（零 `innerHTML` 与内联样式）。
  3. **未完成与拦截通俗引导**：重写 `loop.py` 的停止读取提醒、`_format_incomplete_answer` 与 `_blocked`，以平实中文交代中断原因、已查到的去重成果（含冲突分类）与尚未完成项，并给出具体可执行的下一步提问或排查建议，替代原先晦涩的“本轮未完成交付。最后一步保留给交付，未执行额外工具调用。”。
- **链式封存与独立验证**：严格继承未改的 `mainline_decision_v4_1_sha256.json`（`69720045...`，`860` active），更新 `mainline_agent_v6_prompt_polish_sha256.json`（`f727ac5cc7fab2fd70cb6b3e1917a257df48321e4c7f20f60206c5136a990033`，`863` active / `176` artifacts）；`node --check app/agent_v6/app.js app/agent_v6/artifact_views.js` 通过；独立联合回归 **`432 passed in 127.81s`**（`-W error::FutureWarning`，仅排除 1 项历史 V6.4 O2 源码哈希固定断言）；`manifests.verify_mainline` **`drift=[]`** 且 9 份 F0 清单（830 项）完整。

<a id="agent-v6-peer-projects"></a>
## 2026-12-27 · Agent V6 平级项目管理与工作台对话交付 6 项缺陷闭环

[链式锁](../configs/thesis_evaluation_v3/mainline_agent_v6_peer_projects_sha256.json) · [server_v6.py](../src/pavement_knowledge/agent_v6/server_v6.py) · [unified_project.py](../src/pavement_knowledge/agent_v6/unified_project.py) · [guardrails.py](../src/pavement_knowledge/agent_v6/guardrails.py) · [loop.py](../src/pavement_knowledge/agent_v6/loop.py) · [tools.py](../src/pavement_knowledge/agent_v6/tools.py) · [artifact_views.js](../app/agent_v6/artifact_views.js) · [平级测试](../tests/agent_v6/test_peer_projects.py) · [前端测试](../tests/agent_v6/test_peer_workbench_ui.py) · [交付测试](../tests/agent_v6/test_workbench_delivery.py)

- **平级项目管理与交互副本物化**：
  - `project_management.py`、`unified_project.py`、`server_v6.py`、`project_dialogs.js`、`app.js`、`index.html` 取消对 `road_kg_default`（`高速公路养护项目`）不可删除、不可恢复的特殊限制，支持与其他导入项目完全一致的改名、移入回收站、从回收站恢复、全空项目启动与引导、以及方案一本地模型训练。
  - 在线交互模式（`mode="qwen"` 且未显式指定冻结 `decision_version="v4"`）新建会话时自动物化本地副本并绑定地区项目库（`agent_v5_regional_library`）与地区预测（`v3_3_regional`），使 1 年/5 年任意预算试排（含 2,000 万元）、参数修改与保存项目库全部可用，同时离线研究对照与原始事实库 DuckDB 保持零改动。
- **真实 5 轮在线对话暴露的 6 项根因修复**：
  1. `guardrails.py` 与 `loop.py` 修正人工确认卡展示与流转逻辑：发起/批准确认卡时保留模型正文答复，仅在驳回、过期或违规提前宣称已批准/派工时拦截；已批准/已收到的确认卡在事件通知后不再延续污染后续轮次。
  2. `artifact_views.js` 的 `turnArtifacts` 按成果编号去重并优先保留原始生成回执，消除“同一方案因分页查验被渲染成方案 1～4”的界面重复，同时完整保留审计明细。
  3. `tools.py`、`guardrails.py` 与 `verifiers.py` 区分项目记忆的规划适用年份与实测因果截断年，允许检索 2026 年规划期预算前提而不放松历史案例、项目资料与规范条款的实测截止年边界。
  4. `context_manager.py`、`transport.py` 与 `decision_v4/selector_v4.py` 改进规划分页查验的摘要保留与不支持预算档位的明晰提示。
  5. `guardrails.py` 透传项目记忆版本变更等安全校验原因；`loop.py` 在交付校验驳回且将进入最后一步时追加停读收尾提醒，并按已查成果类型给出针对性下一步建议。
  6. `configs/agent_v6/prompts/workbench.md` 与 `feature_flags.py` 明确正文仅写于 `answer`、纯解释性追问不绑定旧方案字段，并保留对既有历史在线会话提示词（`cc651c96...` / `8f772dd4...`）的续读兼容。
- **链式封存与独立验证**：新增 [mainline_agent_v6_peer_projects_sha256.json](../configs/thesis_evaluation_v3/mainline_agent_v6_peer_projects_sha256.json)（严格继承 `mainline_agent_v6_prompt_polish_sha256.json` `f727ac5c...`，`active=867`、`artifacts=176`，SHA-256 `4780fa0a7a87f5c870c9180a2f823afd96c0b960a51c260e2c5ca412c0723e3f`），更新 `core/manifests.py` 信任锚；前端 JS `node --check` 全部通过；独立运行专项回归 **`202 passed`**、主线与工作台发布联合回归 **`404 passed`**；`manifests.verify_mainline` **`drift=[]`** 且 9 份 F0 归档清单（830 项）`all_intact=True`，事实库摘要保持 `8c1da9faa8f313dca2059fe98ec7b13d2741a0cac5b9996664bcc8b4be3f23a5`。
