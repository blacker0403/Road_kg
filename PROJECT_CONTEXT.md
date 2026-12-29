# 项目接续

## 2026-12-29 · 统一预测模型选择器 `prediction_v3_6` 封存验收与 `8788` 工作台接入

[进度与全量对账](docs/progress.md#prediction-v3-6) · [三轮校准报告](results/research/prediction_selector_eval_20261229_v1/report_round3_calibration.md) · [阶段二复现报告](results/research/prediction_v3_6_sealed_eval_v1/report_phase2_sealed_eval.md) · [新预测包](src/pavement_knowledge/prediction_v3_6/) · [链式清单](configs/agent_v6/releases/workbench_prediction_v3_6_20261229_sha256.json)

- **五场景三轮封存评测（2020–2024，零 2025 数据）**：围绕硬非正自然衰变约束（`H`）、窄路龄修正 S 护栏与双轨非对称有限样本共形校准完成三轮评测。`H` 模型三项中位数回升率（PCI / 四分项 / PQI）全部归零（`0.0%`）；护栏修正 S 将 `S6_HEHUIGUAN` 单周期 PQI MAE 从 `20.4059` 降至 `0.4832`，`TwoStage` 将云罗三年期误差从 `14.10–14.70` 降至 `2.98–3.40`；跨年滚动与供体留一路双轨共形校准使广东 A、B1 与留一路 D 共 10 个核心组合在跨年 `ALL_REAL` 窗口 **10/10 落入 `[75%, 85%]`**（`CrossRoute_B4-H` 全折双轨与冷启动全部通过），云罗正向跳升非平稳波动与单周期空间欠覆盖如实保留。
- **`prediction_v3_6` 与 `8788` 工作台显式接入**：新建独立包 [prediction_v3_6/](src/pavement_knowledge/prediction_v3_6/) 与 [prediction_v3_6.yaml](configs/prediction_v3_6/prediction_v3_6.yaml)，实现确定性五场景分流（A 用 `B4-F1-H`、B1 用 `Ensemble(B3-H,B4-H)`、B2 并列 `B4-H` 与持平、D 用 `CrossRoute_B4-H`、E 用 `TwoStage(B4-H)`）、三集合养护隔离（历史养护自然权重置零，起报清册单元 100% 进入交接）、双轨 Copula 共形区间（观测轨默认复检、自然轨敏感性对照）与分层版本化缓存。阶段二 `sealed_parity` 10 张对照表逐字节零误差（`max_abs_diff = 0.0`），`production_strict` 38 折（171,744 起报单元次）零丢单元、零养护混训、零回升；`8788` 工作台新增 `v3_6` 显式选项并保留 `v3_4` 默认、`v4_1` 决策，绕过 `regional_paths()` 旧版单龄修正 S 缓存，云罗 2022→2024 交接（1,310/1,310 单元）同龄 PCI 降幅加权标准差 `0.2835 / 0.9604`（与求解器节点差 `0`），Excel 415/401 条原公式零变化。
- **验收与链式封存**：完整资产环境全量回归 `tests/prediction_v3_6` + `tests/prediction_v3_5` + `tests/agent_v6` + `test_release_integrity.py` 共 **`1,899 passed, 1 warning in 472.56s`**；链式清单 `workbench_prediction_v3_6_20261229_sha256.json`（`15bfaddc...`，承接 `workbench_prediction_v3_5_maskfix_20261229_sha256.json` `5a8c246f...`）登记新增 21 项、变更 17 项、移除 0 项，主线 **985 项**与历史 F0 九份清单 **830 项**零漂移。

## 2026-12-29 · 广东七线三阶段预测重研与 `prediction_v3_5` 三引擎接入（Hybrid-F0 / B3 / B4）

[进度与全量对账](docs/progress.md#gd-triad-v3-5) · [阶段一](results/research/gd_maint_timing_pattern_20261229_v1/report.md) · [阶段二](results/research/gd_data_stratification_alignment_20261229_v1/report.md) · [阶段三终验](results/research/gd_nn_modeling_20261229_v1/step5_final/report_step5_final.md) · [新预测包](src/pavement_knowledge/prediction_v3_5/) · [链式清单](configs/agent_v6/releases/workbench_prediction_v3_5_20261229_sha256.json)

- **三阶段研究成果（剔除 `MQI` 与废弃 `修补后PCI`）**：① 阶段一核验 76 份原始 `PCI/PQI` 表（60,322 重叠行 `PCI` 零差），建立 14,744 单元 / 68,162 车道年面板并完成 11 通道联合判时与超额提升画像；② 阶段二将 52,764 对转移互斥划为 `C1`（42,931 = `C1A` 38,796 + `C1B` 4,135）、`C2`（2,126，4 类工法）、`C3`（2,446）、`C4`（5,261），因开集对齐未过门槛（A 误收 10.09%、B 族 F1 0.445），第四类半监督权重锁为 `0.0`；③ 阶段三采用方案 B（仅 `C1A + C2` 训练，JTG 5210 精确合成 `PQI`），预注册 `Hybrid-F0`（`N4-F0` 自然 + `N2-F0` 养护）并在 `2024→2025` 一次性解封探索评价（11,052 对）。封存期 P2/P3 上 `Hybrid-F0` 的 `C2` 误差最优（1.987 / 1.581），P2 `C1A` 最优（0.934），P3 捕获率最优（33.03%）；解封期 `C2` 误差低于 `B4-F1`（1.304 vs 1.391），而 `B3-F0/F1` 与 `B4-F1` 在全网误差（1.147–1.170 vs 1.190）及 `C3B` 预警富集（3.19× vs 2.44×）上保持稳健；P2/P3 跨年跨线区间覆盖仍偏低（57.2%–64.2%）。
- **`prediction_v3_5` 接入工作台与智能体**：在 [prediction_v3_5/](src/pavement_knowledge/prediction_v3_5/) 与 [prediction_v3_5.yaml](configs/prediction_v3_5/prediction_v3_5.yaml) 实现 `Hybrid-F0`、`B3`、`B4` 一年期三引擎（单次拟合联合缓存，广东只读底库冷启动 17.64 s、命中缓存切换 0.46–0.52 s，2025 起报 52,764 对分层与前两阶段逐条一致），支持 6 指标、4 类已核验养护情景及缺项 `PQI` 边界；2–5 年外推与冷启动自动沿用 `v3.4`。工作台 `#forecast-version` 新增 `v3_5` 选项与三引擎同址对比表，既有默认（`v3_4 + v4_1`）、19 工具及冻结提示摘要（`18c30025...`）零变动，旧 SQLite 会话自动无损迁移。
- **验收与封存**：研究 5 套件 `76 passed`，`v3.5 / v3.4 / planning_v1 / 工作台` 回归 `207 passed in 328.42s`，JS 语法检查通过；链式清单 `workbench_prediction_v3_5_20261229_sha256.json`（`c3d659a8...`）登记 23 项变更，主线 **963 项**与历史 F0 九份清单 **830 项**零漂移。未重启正式 8788 服务，未提交或推送。

## 2026-12-29 · 广东七线预测与最低达标资金四批实施

[实施与验收报告](docs/gd_planning_v1.md) · [进度记录](docs/progress.md#gd-planning-v1) · [本机逐年核查](results/research/gd_planning_upgrade_20261229_v1/index.html) · [复验方法](results/research/gd_planning_upgrade_20261229_v1/README.md)

- 对应广东七线改进方案第 9.2 节。严格按 PQI > 90、可评车道公里优等路率 > 88% 逐年核算。2025 基年，2026 和 2026—2030 各自只守路率均无需新增工程。保留原工程条件后两期均为同一批首年工程，参考费用 289.4625 万元。两期不可累加。可评覆盖 58.231%，全清册达标待判定。
- 预测 v3.4 与决策 v4.1 保留修正 S 自然基准，短期模型并行复核。分项回升、衰减和复养按工法作情景试算。广云在七线方案下从 2028 年开始低于目标，另作独立反求。优先核对广云检测、拟处治的四个缺项段和地方计价。
- 8788 公开工具参数、提示前缀和规划调用步骤保持原状。项目可选「广东严格路率 v1」，旧版不自动迁移。最终指定回归 2,485 项通过，主线 952 项与历史 F0 九份 830 项无漂移。仅在本机临时项目验收，未改正式工程、重启现行服务或发布。

## 2026-12-29 · 8788 工作台养护工程师测评四阶段复验

[24 项改进与验收明细](docs/agent_v6_engineering_acceptance.md) · [进度记录](docs/progress.md#v6-engineering-acceptance) · [本地复验操作清单](results/research/engineer_ux_improvements_20261228_v1/README.md)

广云 27 表、七线 127 表和七线合并表均可从空白工程完成建项、年度与五年试编和整版核账。七线两种导法的逐桩安排相同。2026 年 2,000 万元试编 240 段，五年总额 5,000 万元且每年 1,000 万元试编 448 段，后者为限时可行解。预算反求、锁定首年续编及安全与水泥台账均有独立核查依据。

新会话显式使用 v3.4 + v4.1。旧会话和程序接口默认保持原值。三套指定测试合计 2,333 项通过，含 Apple MPS 实机补测 2 项。主线 924 项、F0 九份 830 项无漂移。本轮为本机离线复验，未进行真实 Qwen 全量对话复跑或独立盲审，未发布。详见上方验收明细。

## 2026-12-28 · 8788 工作台 Phase 1（P0-01 至 P0-03）

新建工作台会话显式选择 v3.4 预测和 v4.1 决策。旧会话与无版本参数的程序接口保持原契约。路线或桩段技术等级可在导入和项目参数核定，预填可用于 L1 试编。总额、年度上限和规划期独立生效，主界面、已存试编和导出按完整范围核对专项数量。默认不计附加费。

[验收明细](docs/agent_v6_phase1_acceptance.md) · [项目进度](docs/progress.md#v6-workbench-phase1)。指定回归 `2132 passed, 1 warning in 691.83s (0:11:31)`。广云、七路合表、94 份分表的年度方案分别拟安排 134、240、240 段。五年均为限时可行解。工作区子清单接续原有封存，开工前差异另列。未发布，未启动下一阶段。

## 2026-12-28 · Plan B 自然衰减预测与养护对照（工作区已验证，尚未封存）

地区 v3.4 一年期以协变量驱动的 IPCW 无养护自然衰减为主，分开呈现往年习惯与回升诊断。多年曲线删失大幅回升配对。工作台默认显示全项目均值，v4.1 逐年对照无养护与实施后再衰减。缓存结构升为 2。

[广东只读核验与交接](docs/progress.md#plan-b-guangyun)记录指定回归 713 项通过，以及广云原始资料缺少公路等级、情景试算单列的限制。未覆盖原始项目、旧发布锁或冻结模型。

## 当前状态速览（2026-12-27 · Agent V6 平级项目管理与工作台对话交付修复）

| [链式锁](configs/thesis_evaluation_v3/mainline_agent_v6_peer_projects_sha256.json) · [验收记录](docs/progress.md#agent-v6-peer-projects) · [平级项目测试](tests/agent_v6/test_peer_projects.py) · [界面与交付测试](tests/agent_v6/test_workbench_delivery.py) | 主线封存（随本批提交推送） |
|---|---|
| 链式封存 | `agent_v6_prompt_polish`（`f727ac5c...`，863 项）→ `agent_v6_peer_projects`（`4780fa0a7a87f5c870c9180a2f823afd96c0b960a51c260e2c5ca412c0723e3f`，**867 项 / 176 产物**，新增 3 份测试 + 上级锁 1 项、增量修改 21 项，冻结底库与历史清单零修改） |
| 核心修复 | ① **平级项目管理与自动副本**：取消初始路网项目的特殊不可删限制，支持与导入项目同等改名、移入回收站、恢复及空项目状态；交互模式新建会话（非显式 `v4` 静态快照）自动物化本地副本，支持 1 年/5 年任意预算（含 2,000 万元）、参数修改、项目库保存与方案一本地训练，同时保持原始事实底库只读零修改；② **实测对话 6 项根因闭环**：修复人工确认卡吞掉正文并跨轮污染、同份规划方案因分页查验重复展示 4 次、2026 年规划期项目记忆被压回 2025 年、规划分页预览被压成 1 行、记忆版本变更原因被吞与末步停读提醒缺失，并保留旧版提示词（`cc651c96...`）会话兼容 |
| 独立校验 | 前端 `node --check` 退出码 `0`；专项回归 **`202 passed`**，主线与发布联合回归 **`404 passed`**；`manifests.verify_mainline` **`drift=[]`**（867 项活跃 + 9 份 F0 清单 830 项完整），事实库校验码保持 `8c1da9fa...` |

## 当前状态速览（2026-12-27 · Agent V6 工作台自然对话提示词、冲突分类盘点与未完成引导升级）

| [链式锁](configs/thesis_evaluation_v3/mainline_agent_v6_prompt_polish_sha256.json) · [验收记录](docs/progress.md#agent-v6-prompt-polish) · [工作台提示词](configs/agent_v6/prompts/workbench.md) · [回归测试](tests/agent_v6/test_workbench_prompt.py) | 主线封存（已链入 `agent_v6_peer_projects`） |
|---|---|
| 链式封存 | `decision_v4_1`（`69720045...`，860 项）→ `agent_v6_prompt_polish`（`f727ac5cc7fab2fd70cb6b3e1917a257df48321e4c7f20f60206c5136a990033`，**863 项 / 176 产物**，新增 3 项、修改 `agent_v6` 8 个后端模块 + `app.js`/`artifact_views.js` 共 10 项，冻结 `system_prompt.md` 与历史清单零修改） |
| 改动要点 | ① **自然对话与反泄露提示词**：新增 `prompt_variant="workbench"` 与 `configs/agent_v6/prompts/workbench.md`，隔离用户正文与程序结构，仅对新建在线会话启用且兼容续跑历史旧会话，默认前缀（`18c30025...` / 19 工具 / `flags_sha256`）逐字节不变；② **866 项数据冲突可查可见**：在 `inspect_project_inventory` 与 `knowledge_profile` 统一暴露脱敏 `data_conflicts_summary`/`conflict_breakdown`（全项目 866 项、河惠莞 854 项，兼顾附表冲突合并与 2,279 B 回执预算裁剪），左侧悬停与右侧盘点画布同步展示中文分类；③ **未完成/拦截通俗引导**：重写 `loop.py` 停读提醒、`_format_incomplete_answer` 与 `_blocked`，按已查成果、未完成项与下一步操作建议用大白话给足提示 |
| 校验结果 | 独立联合回归 **`432 passed in 127.81s`**（`-W error::FutureWarning`，仅排除 1 项历史 V6.4 O2 源码哈希固定断言）、`node --check` 退出码 `0` 且零 `innerHTML`/内联样式；`manifests.verify_mainline` **`drift=[]`**（863 项活跃 + 9 份 F0 清单 830 项完整） |

## 当前状态速览（2026-12-27 · Decision v4.1 模板融合决策引擎与任意年限工作台标准化输出）

| [链式锁](configs/thesis_evaluation_v3/mainline_decision_v4_1_sha256.json) · [验收记录](docs/progress.md#decision-v4-1) · [引擎源码](src/pavement_knowledge/decision_v4_1/) · [模板适配](src/pavement_knowledge/agent_v6/decision_template.py) | 主线封存（未提交待确认） |
|---|---|
| 链式封存 | `prediction_v3_4`（`d3396c4c...`，847 项）→ `decision_v4_1`（`697200450e7d4b4292ea67482dc6b63ee108edfa82b7829518d22a2d3e9e2be7`，**860 项 / 176 产物**，12 项新增 + 上级锁 1 项、18 项 `agent_v6`/`app` 增量修改、0 移除，旧决策/预测/知识包与 DuckDB 零修改） |
| 核心融合能力 | ① **预防性养护 + 结构性修复统一滚动排程**：支持任意规划年限 $H \in [1, 30]$（1、3、5、8、10…30 年同构），在统一稀疏启停整数规划中每年重筛新劣化单元、同步处理连片最小施工长度、安全优先双层约束与多工法竞争；② **三模式统筹**：`target_inversion`（里程加权优良/优等路率与平均 PQI 达标反演 + 双层精确追加预算）、`gradient_remediation`（逐年递进梯度治差）、`unified_milp`（资金上限下全期净绩效最大化，支持分年/总预算并行与大路网自适应限时）；③ **行政上报口径汇总与通用模板导出**：按 `管养单位 × 行政类别 × 公路技术等级` 汇总，兼容 `v3`/`v4`/`v4_1`/地区项目库输出同构三段式视图与带活公式的 4 表 `.xlsx`/`.csv` |
| 实测与接入 | 广东七条高速（14,170 单元，含 14,090 沥青 / 80 水泥隔离 / 147 安全复核）：5 年 5,000 万统一优化 `gap=7e-6`（1,197 单元 / 454 施工段，预防 30.5 km + 修复 89.327 km，2026–2030 逐年滚动支出）、8 年 8,000 万 `gap=2.7e-7`（1,420 单元 / 530 施工段，2026–2033 连续 8 年滚动安排）、导出 5.29 MB 活公式 `.xlsx`；第一师 436 单元参考工作簿（428 沥青 / 8 水泥）梯度 5 年 237 单元 / 2,765.76 万元、目标反演 5 年 60 单元 / 676.92 万元；Agent V6 与 8788 工作台全链路接入（19 工具、前缀 SHA-256 `18c30025...` 及 `flags_sha256` 逐字节不变，界面零 `innerHTML`/内联样式且去计算机行话） |
| 审查与校验 | 两轮 `review-astra`（`ultra` 只读）独立审查检出的 27 + 12 项缺陷全部闭环；主线封存校验 `verify_mainline` **`drift=[]`**（860 项活跃文件 + 9 份 F0 清单 830 项完整；注：`data/raw/示例/决策设计模板.xlsx` 为用户置入原始目录的重复副本，按受控规范未删改）；封存后复验 `490 passed in 274.44s`（`-W error::FutureWarning`），跨 12 包联合回归 `853 passed`（仅 1 项历史 `decision_v4` 旧版 V6 源码哈希固定断言按设计不改），4 份前端 JS `node --check` 全部通过 |

## 当前状态速览（2026-12-27 · Prediction v3.4 方案一通用自适应性能预测与工作台接入）

| [链式锁](configs/thesis_evaluation_v3/mainline_prediction_v3_4_sha256.json) · [验收记录](docs/progress.md#prediction-v3-4) · [设计文档](docs/prediction_v3_4_universal_design.md) · [横向报告](results/research/prediction_v3_4/prediction_v3_4_report.md) | 主线封存（未提交待确认） |
|---|---|
| 链式封存 | `knowledge_eval` v1（`b3d2e9e4...`，834 项）→ `prediction_v3_4`（`d3396c4c99319328984c5c1bb0a7fcc67742c770e8ef981935be965794efead7`，**847 项 / 176 产物**，13 项新增、10 项 `agent_v6`/`app` 增量修改、0 移除，旧预测包零修改） |
| 方案一通用架构 | 短期 `h=1`：`ThreeState + POT + 全局高斯 Copula + 非对称风险 CQR + OOD`（L3 多年 `regional_three_state_v3_4`、L2 双年 `regional_three_state_lite_v3_4`、L1 单年默认持平/显式 `zero_shot_transfer_v3_4` 1.25× 扩宽，L0 内置走 `annual_v3_3`）；长期 `h=2–5`：路龄锚定修正 S `appendix_c_modified_s_age`（混龄 `regional_stratified`、缺龄 `regional_markov`/负指数），附同址首年耦合差审计与版本化 SHA-256 原子磁盘缓存 |
| 横向基准与接入 | 外部 4 路 160 单元合成测试床 2024→2025 短期富知识层 PCI MAE `2.0981` / RMSE `4.4926` / Top-10% 劣化捕获 `62.50%`（vs 持平 `2.9810`/`5.1445`/`10.00%`、附录 C 修正 S `2.7398`/`5.0291`/`15.00%`）；长期四期等权修正 S PCI MAE `3.6249` / PQI MAE `1.5164`（0 单调上升），两次全量 JSON 逐字节一致；工作台接入 `forecast_version="v3_4"`、`/forecast_model` 与 `/forecast_model/train`（19 工具、前缀 SHA-256 `18c30025...` 及 `flags_sha256` 逐字节不变） |
| 联合校验 | `268 passed in 215.46s`（`tests/prediction_v3_4` + `v3_3` + `agent_v6` + `agent_v6_4` + `knowledge_eval`，`-W error::FutureWarning`）· 4 份 JS `node --check` 通过、0 `innerHTML`/内联样式 · `--verify-only` **`drift=[]`**（9 份 F0 清单 830 项完整） |

## 当前状态速览（2026-12-27 · `knowledge_eval` v1 知识层统一测评系统与 H1 泄漏闭环）

| [链式锁](configs/thesis_evaluation_v3/mainline_knowledge_eval_v1_sha256.json) · [验收记录](docs/progress.md#knowledge-eval-v1) · [报告](results/research/knowledge_eval_v1/knowledge_eval_report.md) | 主线封存（未提交待确认） |
|---|---|
| 链式封存 | 本地无上限模式（`69fcf1c3...`，`9933b93`，812 项）→ `knowledge_eval` v1（`b3d2e9e40caa9ea55d63e9e10b69583e443024b7f08f4b4e6619471895a5aff9`，**834 项 / 176 产物**，25 项新增/更新，0 移除） |
| H1 泄漏闭环 | 首轮 K-E5 `GUARD-17` 捕获广云 G80 2025 H1 隔离漏洞，独立审查扩检至 **1,308** 个阻断键（直接 PQI + 配对 PCI + 父走廊传播），剔除 **36 例**受污染 B 级案例（`1,730 → 1,694`：父走廊 `303→286`、子案例 `1,427→1,408`）；K3 实测样本 H1 重合 `11/128 → 0/128` |
| 真实 MPS 测评 | **`63/63 PASS`**（`196.95s`，`bge-m3` & `bge-reranker-v2-m3` `mps / torch.float16 / fallbacks=0`）：K-E1 3,091 锚点 0 失配；K-E2 `M4 R@10=88.96%`、`common_60 v4_1→v4_3 41.67%→95.00%`、端到端多跳 `M6` 节点 50% / 有向链 20%；K-E3 对齐/6 类冲突 F1=1.0、128 实测病害独立判据 0 分歧；K-E4 `D4 R@1=100%` / 15 安全探针全过；K-E5 `52/52` 探针 0 漏；K-E6 `14,090` 单元 / `30` VoI 点 / 盲评 `24` 对（`11` 差异、`0o600`） |

## 当前状态速览（2026-12-27 · Agent V6.5 本地模型无上限调用模式）

| [链式锁](configs/thesis_evaluation_v3/mainline_agent_v6_unlimited_local_sha256.json) · [验收记录](docs/progress.md#agent-v65-unlimited-local) | 主线封存（未提交待确认） |
|---|---|
| 链式封存 | UI 精简（`7e2f9107...`，`9f623b6`，810 项）→ 本地无上限模式（`69fcf1c32f2abf0e4189ffdd4c2da5abea62521cd4ea54ff5753f29e3f562c74`，**812 项 / 176 产物**） |
| 改动与校验 | `max_calls=None` / `run_server.py` 默认 `--max-calls 0` · 独立审计账本 `v6_qwen_unlimited.sqlite3` 不触碰旧 `v6_qwen.sqlite3` · 前端显示「已用 N 次」· `349 passed in 84.66s` · `--verify-only` `drift=[]` |

## 当前状态速览（2026-12-27 · Agent V6.5 养护工程师视角 UI 精简）

| [UI 链式锁](configs/thesis_evaluation_v3/mainline_agent_v6_ui_polish_sha256.json) · [验收记录](docs/progress.md#agent-v65-ui-polish) | 主线封存（已推送 `9f623b6`） |
|---|---|
| 链式封存 | V6.5（`fc1729ab...`，`9c00403`，808 项）→ UI 精简（`7e2f9107fa473b99f076ae48bdf8ad82c657f33105699397e9d6129e35136f01`，**810 项 / 176 产物**） |
| 改动与校验 | 隐藏原始 `数据版本`/参数哈希、统一 `数据状态`、`新建会话` 默认 `research_v4`、折叠 `版本组合`/`研究快照` 至「科研对照与高级选项」、修复 WebKit 双箭头 · `324 passed in 79.49s` · `--verify-only` `drift=[]` |

## 当前状态速览（2026-12-26 · Agent V6.5 通用养护决策知识层与工作台封存）

| [V6.5 链式锁](configs/thesis_evaluation_v3/mainline_agent_v6_5_sha256.json) · [验收记录](docs/progress.md#agent-v65-release) | 主线封存（已推送 `9c00403`） |
|---|---|
| 链式封存 | `agent_benchmark` v3（`2bc09116...`，792 项 / 172 产物）→ V6.5（`fc1729ab331f7d2d3304e198302d4f02432a81a3f9ac81fdb81338e57a3887f4`，**808 项 / 176 产物**，冻结层与 DuckDB 零修改） |
| 核心升级 | ① 规范 `v4_3` 批量签核 275 条（`3,091` 逐字核验、`207` 隔离、`240` 待审边未启用）+ 在线 `EmbeddedKnowledgeGraph` / PCST；② JTG/T 5310-2026 七类表 + 冲突账本 + 项目本地案例（排除 H1 隔离与计划/未实施记录）；③ 父子分块 + 项目隔离只读 `sqlite-vec`/FTS5（作用域内词法统计）+ 内网视觉摘要适配器；④ 消除内置/地区二元划分，统一 8788 工作台与首次写入 Parquet 副本 |
| 独立校验 | `tests/agent_v6` **`1337 passed`** · 发布测试 **`155 passed`** · `agent_benchmark` **`135 passed`** · `--verify-only` **`drift=[]`**（9 份 F0 清单 830 项完整）· 离线基准 **`112/112`**（`100.00%`）· 19 工具 / 默认语料 `v4_1` / 前缀 SHA-256 不变 |
| 视觉与旧锚 | 内网 `qwen4-35b-a3b` 复测 `input_modalities=["text"]`（`endpoint_vision_disabled`，优雅降级至 OCR + 元数据，保留刷新接口）；`tests/agent_v6_4` `51 passed, 1 failed, 4 errors`（仅 2 项历史 V6.4 O2 源码哈希固定校验按设计不改） |
| 浏览器验收 | 临时 `127.0.0.1:18788` 实测：`高速公路养护项目` 无“只读论文基线”锁、七类覆盖 `6/7 类`、离线仅本机处理提示清晰、规范与审校轨迹正常、`0` 控制台错误、`24/24` 请求 HTTP 200 |

## 当前状态速览（2026-12-26 · `agent_benchmark` v3 去簇 64 题开发回归）

| [v3 链式锁](configs/thesis_evaluation_v3/mainline_agent_benchmark_v3_sha256.json) · [验收记录](docs/progress.md#agent-benchmark-v3-dev-regression) | 主线封存（未提交待确认） |
|---|---|
| 链式封存 | v1（`0bdebe75...`，784 项）→ v2（`f9b0fffc...`，787 项，`19bb899`）→ v3（`2bc0911692d13e0486c325c1aa9bcef8ebba174b71630ba4ed3c8cc009cdb8b1`，792 项，冻结层零修改） |
| 64 题去簇回归集 | `287` 完整公开题 → **`64` 题覆盖全部 `51` 簇**（`G=24 / M=40`、`table=51 / lookup=3 / sim=10`、`27` 列 `6,423` 单元零丢失、`23` 委托材料、描述性统计无 McNemar p） |
| 独立校验 + 真实 Qwen4 回归 | `293 passed in 54.20s` · `--verify-only` `drift=[]` · `qwen4-35b-a3b` 38m26s（`legacy 15/64` vs `research_v4 11/64`；安全 `51→56`、锚定 `53→56`、模拟隔离 `5→3`、`L1 6→8`、`S 8→11`；落后集中在多轮/门禁流程；盲评零泄漏） |

## 当前状态速览（2026-12-26 · `agent_benchmark` v2 核验校准）

| [v2 链式锁](configs/thesis_evaluation_v3/mainline_agent_benchmark_v2_sha256.json) · [验收记录](docs/progress.md#agent-benchmark-v2) | 主线封存（已推送 `19bb899`） |
|---|---|
| 链式封存 | v1（`0bdebe75...`，784 项，与 HEAD 逐字节一致）→ v2（`f9b0fffc111de6e61b3e34816fad866580d9dffea3a4e438484cf41e2aca6833`，787 项，冻结层零修改） |
| 暴露与续跑 | `suite_version="v2"` · 全部 28 题标为 `v1_regression`（`15` 条完整对话复用，`0` 早期历史题库重叠）· `pilot_config.json` 含评分模块摘要 |
| 独立校验 + v2 真实 Qwen4 预实验 | `261 passed in 48.81s` · `--verify-only` `drift=[]` · `qwen4-35b-a3b` 10m23s（E1 `legacy 3/16` vs `research_v4 4/16`，证据锚定 `16/16`；E2 `4/12` vs `2/12`；总 `13/56`，盲评零泄漏） |

## 当前状态速览（2026-12-26 · 统一模块化 `agent_benchmark`）

| [统一注册表](configs/agent_benchmark/benchmark_registry.yaml) · [验收记录](docs/progress.md#agent-benchmark) | 主线封存（纯增量） |
|---|---|
| [Benchmark 链式锁](configs/thesis_evaluation_v3/mainline_agent_benchmark_sha256.json) | Agent V6.4 → Agent Benchmark · 784 项活跃文件 · SHA-256 `0bdebe7566adc7567ba2c07587315955229c2f62271da4df7077c4828cdbb39f`（原 759 项零修改） |
| [暴露审计](configs/agent_benchmark/exposure_registry.json) | 旧 400 题 `400/400` 暴露（降级 `dev_regression_only`，100 题缺公开问句）；28 道新题 `0` 重叠（`E1=16 / E2=12`） |
| [三层离线预检 + 28 题真实 Qwen4 配对预实验](docs/progress.md#agent-benchmark) | 离线预检 708 条（V6 原生 `112/112`）；真实 `qwen4-35b-a3b` 56/56 有效、0 故障（E1 `legacy 1/16` vs `research_v4 3/16`；E2 `1/12` vs `0/12`；待独立人工盲评复核） |

## 当前状态速览（2026-12-25 · Agent V6.4 O4c）

| [技术索引](docs/agent_v6_4_architecture_index.md) · [验收记录](docs/progress.md#agent-v6-4) | 主线封存 |
|---|---|
| [V6.4 链式锁](configs/thesis_evaluation_v3/mainline_agent_v6_4_sha256.json) | Decision v4 → Agent V6.4 · 759 项活跃文件 · SHA-256 `44e4e6f3d42fe934edb196e01a431cef5b7f71d4e8b0103fd4b1a4c1b725cda9` |
| [发布清单](results/research/agent_v6_4/manifest.json) | `registered_mainline_release=true` · 25 项输出 · 默认 `legacy` · 19 个工具 · 8 个图件摘要不变 |
| [离线确定性评测](results/research/agent_v6_4/agent_v6_4_report.md) | B4 46/48 · 自然检索留出 2/12 → 9/12 · 门禁重放 11/11 · 外部模型调用 0 |

## 当前状态速览（2026-12-25 · Decision v4 D5）

| [验收与复现](docs/progress.md#decision-v4) · [技术索引](docs/decision_v4_architecture_index.md) | 主线封存 |
|---|---|
| [D4 链式锁](configs/thesis_evaluation_v3/mainline_decision_v4_sha256.json) | P3.3 → Decision v4 · 737 项活跃文件 · SHA-256 `e9012a7f5f6c2730bc42c8e09e94661f9894c3cd1450fee7fb1661d7bb3aabd9` |
| [决策快照](results/research/decision_v4/manifest.json) | `registered_mainline_release=true` · 36 项代码、2 份配置、67 项输入、42 份输出 · D1/D2 共 26 个文件原件未改 |
| [计算与复核](results/research/decision_v4/decision_v4_report.md) | 14,090 单元、388 个严格候选、2,493 个默认选项 · 6 份台账、4 组图 · 221 次求解中 18 次限时，最大相对 gap 2.132925% |
| 参考方案 | 2026 年 500 万元档 58 段、4,990,756.25 元 · 2026–2030 年 2,000 万元档 61 段、6,649,256.25 元 · 119 段均待 L2 核验，全网 KPI 均为 `undetermined` |
| V6 | 默认 `decision_version="v3"`、`forecast_version="v3_1"` · 显式选用 `decision_version="v4"` · 只读参考价，规范待审 |
| D5 验收 | 联合回归 167 通过、0 失败、0 跳过 · Phase E 376 项、9 份 F0 清单 830 项 · 主线与发布清单 `drift=[]` |

## 当前状态速览（2026-12-25 · Prediction v3.3）

| [P1–P5 验收](docs/progress.md#prediction-v3-3) · [技术索引](docs/prediction_v3_3_architecture_index.md) | 当前版本 |
|---|---|
| [链式主线锁](configs/thesis_evaluation_v3/mainline_prediction_v3_3_sha256.json) | K4.2 → Prediction v3.3 · 715 项 · SHA-256 `f6bd9f4c6a34a64ac1d68c9311a63d88becab8e59f352921e1e6506093a59b6a` |
| [运营快照与清单](results/research/prediction_v3_3/manifest.json) | 2025 起报 · 年度 14,090 单元，完整 8,634、仅 PCI 5,456 · 五年 352,250 行 · `registered_mainline_release=true` |
| [V6 选择器](results/research/prediction_v3_3/model_selection_matrix.json) | 默认 `v3_1`，显式 `v3_3` · 1 年观测预警 · 2–5 年路龄修正 S · 交通荷载及 IPCW 压力测试使用机理模型 |
| 验收边界 | 2025 标签仅作解封后探索性评价 · JTG 5210-2018 表 4.0.2 注 1 待审核 · 8 项审查修复 · 联合概率子集违规 0 |
| P5 复验 | Phase E 主线与发布清单 `drift=[]` · 9 份 F0 清单 830 项 · 联合回归 158 通过、0 失败、1 条 joblib 警告 |

## 当前状态速览（2026-12-25 · Knowledge v4.2）

**Knowledge v4.2（数据底座层 A–F 全量升级、独立审校 16 项 P1/P2 修复、MPS 九组检索与链式主线封存）已完成验收。** [技术索引](docs/knowledge_v4_2_architecture_index.md) · [验收记录](docs/progress.md#knowledge-v4-2) · [技术数表](results/research/knowledge_v4_2/knowledge_v4_2_report.md)。严格遵循行业强制性规范（16/16 条文逐字核验零失配，`research_prior_or_scenario` 严禁覆写 JTG 强制条款）、反防御性分层建模及零论文正文约束：① **规范语料三层分级与隔离（`normative_corpus.py`）**：`3,298` 条 = `2,816` `approved_normative` + `275` `verbatim_verified_pending_human_signoff`（保留 `JTG 5210-2018` 256 与 `JTG/T 5521-2019` 19 原待审状态）+ `207` `quarantined`（含完整保留 `GD-APPENDIX-A-COST` 9 待审 + 1 冲突与 `JTG 5211-2024` 141 冲突）；写入前解析符号链接/硬链接拦截受控目录；② **语义视图、分层筛查与公理（`holistic_view.py`、`mechanism_screening.py`）**：14,090 H2 单元统一写入 `has_alligator_crack`/`has_non_patch_distress`；桥隧相交未知保留待核；未完成双点取芯保留 L2 待核（仅明确不合格触发 `NEG`）；参考表 `JTG 5421-2018` 表 5.6.2 改为 `advisory_soft`；§5.5.3 预处理（非修补病害，2,640 对）与 §A.2.7 龟裂双点取芯分离；统计分列触发/非否决仍待核（桥梁荷载 `1,008/720`、双点取芯 `225/165`、隧道净空 `48/48`）；4 项证据公理全部 `0` 违规；③ **清洁留出与 MPS 检索（`empirical_voi.py`、`corpus_retrieval_eval.py`、`agent_v6/{knowledge_index,transport,verifiers}.py`）**：2025 H2 PSSI 留出剔除 70 条广云 `quality_blocked` 记录得 `n=1,203`；默认 `v4_1`（2,468）不变，显式 `v4_2` 支持 `include_verbatim_verified_pending` 与带连字符公式/分表精确匹配及回执/校验兼容；Apple Silicon MPS `torch.float16` 零回退 9 组 `Exp-K3b`（4 隔离探针零泄漏）`Recall@10` 依次为 `v4_1` `0.125` → `v4_2_approved`（2,816）`0.375` → `v4_2`（3,091）`1.000`（重排 `R@1=0.9167`、`MRR@10=0.9583`、`nDCG@3=0.9692`）；④ **独立盲评与链式封存（`blind_review_v4_2.py`、`mainline_knowledge_v4_2_sha256.json`）**：新母版 `blind_pack_v4_2_r1/` 将公开抽样种子 42 与 CSPRNG A/B 置换解耦并校验 `sealed_key_sha256`（`0600` 密钥、36 对 / 216 空白格，待独立道路工程师评阅；旧 `blind_pack_v4_2/` 与 `thesis_evaluation_v3/blind_pack/` 保持原封）；链式登记 `configs/thesis_evaluation_v3/mainline_knowledge_v4_2_sha256.json`（SHA-256 `6cf5662646f8b1ca9ccaa5442474ea1ce715d484e81492dc4f3d82e90b6a7db3`，693 项活跃文件，仅增 26 项与改 3 个 `agent_v6` 文件），联合回归 **357 passed**（`-W error::FutureWarning`），Phase E `--verify-only` 全部 **`drift=[]`**。

## 当前状态速览（2026-12-25）

**Agent V6.3.1 地区五年养护项目库（路线一）与只读 Exp-D3 已完成接入、验收与主线增量封存。** [独立入口](http://127.0.0.1:8788/agent_v6/) · [验收记录](docs/progress.md#agent-v63-five-year)。在不修改任何历史冻结模块（`agent_v5`、`decision_v3`、`knowledge_v4_1`、`prediction_v3_1/v3_2`、历史清单及受控资产）、保持 **19 工具（< 20）** 的前提下完成三项增量落地：① **地区五年多模型规划接入（`plan_summary.py`、`domain_adapter.py`、`tools.py`、`transport.py`、`context_manager.py`、`async_jobs.py`、`guardrails.py`、`verifiers.py`、`schemas.py`）**：直通 `agent_v5.regional_library.build`，支持 `decay_model`（`markov`/`modified_s`/`exponential`/`piecewise`）四衰减模型切换、2026–2030 逐年汇总（支出、碳排放、安排/储备/待核单元、累计改善与分组目标达标评估），回执在 2,500 B 预算内优先完整保留五年年度序列；默认路网 `road_kg_default` 仍保持 `decision_v3` 单期连片试排并在请求五年期时返回 `annual_only` 提示；冻结前缀 SHA-256 更新为 `18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2`；② **人工确认持久化与 8788 工作台五年视图（`server_v6.py`、`app.js`、`artifact_views.js`、`styles.css`）**：AI 试排只读不落库，新增 5 个宿主接口（`GET /libraries`、`GET /libraries/{id}`、`GET /libraries/{id}/export.csv`、`POST /libraries/save_from_artifact`、`GET /sessions/{sid}/artifacts/{aid}/export.csv`），保存强制本机回环 + 显式同源 `Origin` + `X-V6-Host-Token` + 锁外复算核对单元范围/金额/明细/双版本与删后恢复 ABA 防护（默认路网/L1/反事实返回 422，陈旧版本返回 409）；右侧 `renderPlan` 展示 2026–2030 年度表、可折叠达标评估表、人工确认保存条、已存版本抽屉、预览/已存 CSV 下载与 `首次需求年`/`实施年份` 列（全零 `innerHTML` 与零内联样式，经 WebKit 端到端核验）；③ **独立只读论文实验脚本（`scripts/agent_v6/run_exp_d3_five_year_library.py`）**：支持 `--synthetic` 与真实项目只读临时副本（`--project-dir` + `--project-id`）运行 Exp-D3a（4 衰减模型）、Exp-D3b（5 决策策略）与 Exp-D3c（0%–120% 预算前沿），输出 4 份 CSV、JSON、中文报告及 2 组 600 DPI PNG+SVG 论文图表（重跑逐字节一致）。已链式登记增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_3_1_sha256.json`（SHA-256 `5ade83ad8103bcc2a9e312aefaf86db7e7214281cc4237db39e0e217ff97894e`，667 项活跃文件，保留 `mainline_agent_v6_3_sha256.json` 及全部历史清单原封不动）；`tests/agent_v6`（不含发布测试）**1,208/1,208** + 联合发布与五年集成回归 **90/90** + `agent_s02` **6/6**（`-W error::FutureWarning`）；112 题全量离线基准 `seed=42` 与 `seed=71` 均 **112/112（100.00%）**（`false_completion=0%`、`prefix_stable=100%`、`privacy_breaches=0`、`infra_errors=0`）；Phase E `--verify-only` 主线 667 项及 9 份历史 F0 清单 830 项全部零漂移。

## 当前状态速览（2026-12-23）

**Agent V6.3 工作台「关联结构化附表」与多年度检测表追加已完成验收、真实广云高速全套 Excel 浏览器联调与主线增量封存。** [独立入口](http://127.0.0.1:8788/agent_v6/) · [验收记录](docs/progress.md#agent-v6-3)。针对多年度年度检测表追加与结构化工程附表（交通流量、路面结构、路段基础信息）挂载需求，在不修改 `agent_v5`、保持 **19 工具（< 20）** 与默认冻结前缀哈希（`ce5e554818cf209731337fc21786850721d682d75546f3de7def8a5f3a192feb`）逐字节不变的前提下落地 3 项增量能力：① **结构化附表与多年度追加引擎（`supplemental_tables.py`、`domain_adapter.py`、`schemas.py`、`transport.py`）**：支持无视受损 Excel `<dimension>` 缓存与空白尾列/封面页的稳健读取、4 类表角色自动识别（`traffic`/`structure`/`section`/`inspection_append`）、宽表 `路段一..五`（`@1..@5`）无重复展平、**实测优先 + 冲突留痕（`join_audit.jsonl`）**、交通量严格因果截断（`traffic_year <= as_of_year` 且禁止给无年份实测交通补造年份，同时保留仅重车表有效实测）、路面结构未知生效时间仅作证据留存不改写历史 `pavement_type`、构造物类别冲突禁止借用桥面厚度、不可变实测底表快照（`base_panel.parquet`/`base_units.parquet`/`initial_panel.parquet`）与可逆启停幂等重建、跨年原格物理列追溯（含重复列/无名列与 Parquet 标量归一化）、以及并发发布/读取锁一致性与按查询范围精确统计的 `SupplementalTablesSummary`；② **受控 HTTP 接口（`server_v6.py`）**：新增 8 个地区项目表接口（列表、上传暂存、切表/切角色预览、试关联预览、带 `expected_version` 409 保护的正式确认、SHA-256 原件下载、可逆启停切换及 `DELETE /tables/staging/{token}` 暂存清理 + 24h 过期回收）；③ **Alpine Civil 工作台前端（`index.html`、`styles.css`、`app.js`、`project_dialogs.js`、`artifact_views.js`，由 Gemini Neon 精修）**：左侧新增「关联结构化附表」入口（默认路网展示只读基线说明，地区项目提供上传识别→映射/宽表分段核对→试关联覆盖与冲突预览→绑定不可变预览快照确认的三步引导流、409 版本刷新防陈旧确认、关闭弹窗仍同步版本与已登记原件/附表可逆回滚管理），右侧「实测与追溯」面板新增附表覆盖摘要条与「表格类型」列，「性能预测」面板仅在真实启用交通增长情景时显示「含重车交通情景」徽章（全零 `innerHTML` 与零内联样式）。经 `review-astra`（`ultra`）独立对抗审计全量修复 **17 项前后端缺陷（4 P1 / 12 P2 / 1 P3）**；真实 Chromium（`1440×900`）以 OneDrive 真实广云高速全套 5 份 Excel 完成默认路网只读保护→2024 基线追加 2025 PQI（2,984 行）→依次自动识别并关联交通流量（2,896/2,984，97.1%，如实留痕 2 冲突 8 歧义）、路面结构（2,984/2,984，100%，如实留痕 56 构造物冲突）、路段信息（56 列宽表，100%，解锁服役年限）→可逆停用回滚/重新启用→内网 `qwen4-35b-a3b` 盘点+追加 2025 行原格核验通过（`S53 / 100`）+ 五年 PCI 预测全链路实测（0 控制台错误、0 失败请求）。已链式登记增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_3_sha256.json`（SHA-256 `06d46b98d1ceb93347f94aec1fa0758355bc1cf1abeaba43323d9a09bac6dcbd`，663 项活跃文件，保留 `mainline_agent_v6_2_sha256.json` 及全部历史清单原封不动），联合回归 **1,265/1,265**（`tests/agent_v6` **1,249/1,249**）+ `agent_s02` **6/6**（`-W error::FutureWarning`），Phase E `--verify-only` 零漂移。

**Agent V6.2 工作台「项目补充资料」上传管理与政区/路段检索隔离已完成验收、真实浏览器联调与主线增量封存。** [独立入口](http://127.0.0.1:8788/agent_v6/) · [验收记录](docs/progress.md#agent-v6-2)。响应非结构化项目资料（Word `.docx`、`.pdf`、`.md`、`.txt` 及巡查图片）挂载需求，在不修改 `agent_v5`、保持 **19 工具（< 20）** 与默认冻结前缀哈希（`ce5e554818cf209731337fc21786850721d682d75546f3de7def8a5f3a192feb`）逐字节不变的前提下落地 3 项增量能力：① **工作台资料管理后端（`server_v6.py`）**：只读复用 `agent_v5.regional_materials` 与 `server_uploads.multipart_file(..., with_scope=True)`，新增 4 个受回环+同源+显式 `X-V6-Host-Token` 保护的地区项目端点（`GET/POST /api/v6/projects/{id}/materials`、`GET .../materials/{key}`、`POST .../materials/{key}/active`），落实 100 MiB 流式边界截断（413）、重复登记 409、锁外扫描/提取与提取期删项（含删后秒恢复 ABA）原子回滚、下载与恢复前 SHA-256 原件核验、缺失原件仍允许撤回、以及 `withdrawn` 符号链接防护；② **政区与路段级检索及引用复核隔离（`domain_adapter.py`、`knowledge_index.py`、`tools.py`、`transport.py`）**：将宿主 `section`（政区）与 `segment_id`（及单路段唯一可确定的路线/政区）贯穿到 `search_project_documents` 与 `validate_knowledge`，更新脱敏外发匹配层级为 `segment|region|route|project`（敏感位置名/文件名/原文不外发）；③ **Alpine Civil 工作台前端（`index.html`、`styles.css`、`app.js`、`project_dialogs.js`，由 Gemini Neon 精修）**：左侧新增「项目补充资料」入口，默认路网展示只读基线说明，地区项目支持文件上传（含分类/路线/政区、成文年与可用年成对排布、时点认识论提示、上传中全表单锁定与按可用年区分确认文案）、实时关键词正文/表格命中检索、原件附件下载、及撤回/恢复启用（全零 `innerHTML` 与零内联样式）。经 `review-astra`（`ultra`）独立审校全量修复 **8 项代码/并发/安全缺陷**，并在真实 Chromium（`1440×900`）以实际 `养护措施费用.docx`（67,764 B、提取 99 块）完成默认路网只读保护→地区项目上传→关键词命中表格行→原件下载→撤回/恢复→内网 `qwen4-35b-a3b` 问答调用 `search_project_documents` 并在右侧自动展开「规范与资料」卡片全链路实测（0 控制台错误、0 失败请求）。已链式登记增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_2_sha256.json`（SHA-256 `264c18fe037d5a988eb7986e310babec2d10bb7dfaf51d5ad219f9c247ea0301`，660 项活跃文件，保留 `mainline_agent_v6_1_sha256.json` 及全部历史清单原封不动），联合回归 **1,171/1,171**（`tests/agent_v6` **1,155/1,155**）+ `agent_s02` **6/6**（`-W error::FutureWarning`），Phase E `--verify-only` 零漂移。

**Agent V6.1 开放对话行为与只读参数摘要修复已完成验收、实机复验与主线增量封存。** [独立入口](http://127.0.0.1:8788/agent_v6/) · [验收记录](docs/progress.md#agent-v6-1)。针对 `8788` 工作台真实对话中“纯咨询提问误触发预测/规划执行或伪造记忆草稿”的根因取证，在严格遵守《AI Agents in Depth》与 `AGENTS.md` §9（**不新增中文词法正则、保持 19 工具 < 20、不削弱任何因果/隐私/交付门禁**）的前提下落地 5 项架构修复与 2 项实机发现加固：① **工作台开放 Qwen 对话传 `required=[]`**（`server_v6.py`），解除旧 CLI 子串启发式 `requested()` 对自然提问的强制派工，同时 `CompletionGate` 仍严格核验模型实际声明的每项交付、ID、年限、计数与分版均值；② **空只读检索回执作为“无命中证据”**（`guardrails.py`、`status_bar.py`、`verifiers.py`），非必需的 `project_memory`/`project_documents`/`historical_cases`/`normative_refs`/`measured_query` 空查询不再倒逼 `propose_project_memory` 写草稿，且严禁空回执充当 `forecast`/`plan`/`scenario_plan`/`screening`/`readiness`/`inventory` 或评测必交成果、严禁掩盖同行 `partial` 或支撑虚构均值；③ **开放对话跨指标/按年探索性实测只读引用**（`status_bar.py`、`loop.py`、`tools.py`、`subagents.py`、`verifiers.py`），允许本轮显式引用的跨指标/指定年 `query_measured_records` 而不污染 `active_scope`，并在读取层即强制资料可用时间截断、区分宿主显式绑定与自动推断的“全部路段”、同步保障自动复核员范围对齐；④ **精简系统提示“咨询与执行边界”条款**（`configs/agent_v6/system_prompt.md`，更新默认冻结前缀哈希 `ce5e554818cf209731337fc21786850721d682d75546f3de7def8a5f3a192feb`）；⑤ **在既有盘点与就绪评估工具中只读公开脱敏 `project_parameters_summary`**（`domain_adapter.py`、`schemas.py`、`transport.py`、`verifiers.py`），仅公开可信目录中的规范工法 ID、拦截自定义报价别名及本地路径外发；并经内网实机复验补充修复 **非 PCI 就绪评估静默按 PCI 返回** 与 **新会话先盘点后就绪评估的默认截止年冲突**（含旧会话问题制品复用防护）。经 `review-astra`（`ultra`）独立对抗审计全量修复 **8 项实证缺陷（2 P1 / 6 P2）**；112 题全量离线基准 `seed=42/71` 均 **112/112（100.00%）**（`false_completion=0%`、`prefix_stable=100%`、`infra_errors=0`、`privacy_breaches=0`）；内网 `qwen4-35b-a3b` 复现全部 6 个真实提问 + PCI 概览 + 2025 PQI 追问 + 地区项目预算参数查询共 **9/9 轮 22 秒全通过**（`delivery_status=complete`、`gate_codes=[]`、0 误触发、0 敏感外发）。已链式登记增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_1_sha256.json`（SHA-256 `128f9c82860e0b4a0c8370d9632f445b712ee23481ce27f58eb612ca39eeba3d`，659 项活跃文件，保留 `mainline_agent_v6_workbench_v2_sha256.json` 及全部历史清单原封不动），联合回归 **1,127/1,127**（`tests/agent_v6` **1,111/1,111**，含新增 `test_inquiry_and_params_fixes.py` 84 项 + `test_server_v6.py` 64 项）+ `agent_s02` **6/6**（`-W error::FutureWarning`），Phase E `--verify-only` 零漂移。

## 当前状态速览（2026-12-22）

**Agent V6 自适应养护决策工作台（独立端口 `8788`）已完成开发、视觉精修与 Markdown 排版升级、浏览器与内网 `qwen4-35b-a3b` 实机验收及主线增量封存。** [独立入口](http://127.0.0.1:8788/agent_v6/) · [验收记录](docs/progress.md#agent-v6-workbench)。严格遵循负责人要求与封存零侵入约束（全部核心 Stage 1–6 及 V5.3 文件零改动）：① **彻底移除 S03、只接管现行 `workspace` 工程项目**：只读挂载默认 7 路线示范路网 `road_kg_default`（2020–2025 年、14,832 单元）并完整沿用 V5.3 地区多表导入、中文字段匹配、重命名/回收站恢复及版本化预算/单价参数编辑，同时在 `<project_dir>/originals/` 保留只读原件以支撑本地原格核验；② **无常驻静态“研究工作台”页签栏，按 Agent 本轮实际成果自适应展开右侧结果画布**：空会话默认折叠，对话结束后仅呈现本轮实际调用工具/技能对应的专项工程视图（8 类零 `innerHTML` 安全视图，规范视图按 `artifact_id` 去重，五年预测 SVG 图表带网格线/白环节点/色块图例）；③ **安全 DOM Markdown 排版与 Alpine Civil 视觉精修（v2）**：新增零 `innerHTML` 模块 `app/agent_v6/markdown.js`，完整渲染 LLM 回答中的多级标题、分段/换行、嵌套有序/无序列表、Markdown 表格、引用块、代码块/行内代码、加粗与安全 HTTP(S) 链接，并对无换行中文长段（`一、/二、/三、`、`①/②/③`、`（1）/（2）`）按原文边界无损自动分段（零字符丢弃），同时经 Antigravity Neon 完成整体视觉层次、松绿玻璃顶栏、分组侧栏卡片、高对比度对话气泡、分段式结果页签与三点思考动效精修。经 `review-astra`（`ultra`）全量修复 **17 项缺陷**及真实浏览器（`1440×900`）离线 + 内网 `qwen4-35b-a3b` 全链路复验（0 控制台错误、0 失败请求、`实测明细` 右侧留白 `+28.0px` 无裁切）。已链式登记增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_workbench_v2_sha256.json`（SHA-256 `a0a941600d8a83df5f8ac9d16245057b3dc03d9622cb049c17bb3ced6976ce99`，657 项活跃文件，保留 `mainline_agent_v6_workbench_sha256.json` 与 Stage 6 及全部历史清单原封不动），联合回归 **1,032/1,032**（`tests/agent_v6` **1,016/1,016** + `agent_s02` **6/6**，`-W error::FutureWarning`），Phase E `--verify-only` 零漂移。`uv` 启动命令：`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src uv run --frozen --no-sync python -B scripts/agent_v6/run_server.py --host 127.0.0.1 --port 8788 --mode qwen --surge`。

**Agent V6 阶段 6（最终阶段，第 9 章 9.1–9.3：基于失败轨迹与首错前缀的离线持续进化与自动回归闭环）已完成验收并完成主线清单登记，6 阶段 `agent_v6` 研发路线图全面收官。** [详细设计规格](docs/superpowers/specs/2026-12-22-agent-v6-stage6-design.md) · [验收记录](docs/progress.md#agent-v6-stage6)。严格对齐 6 阶段总路线图与《AI Agents in Depth》（v3.0）第 9 章（9.1–9.3，跳过第 8 章参数微调、坚持反过度工程化）并落实负责人 1-A / 2-A / 3-A 决策：① **版本化只追加经验库与三边界离线进化控制面（`experience_bank.py`、`evolution_loop.py`、`run_evolution.py`）**：保持 **19 工具（< 20）** 与默认冻结前缀（`38,808 B`、SHA-256 `c6417510...`）逐字节不变；SQLite 只追加事件日志 `v6_evolution.sqlite3`（`WITHOUT ROWID` + 不可变触发器、反污染入库门禁、ACE `propose/activate/supersede/merge/retire/rollback`、不可变内容寻址策略快照目录、`<=320B` 首轮 `<experience_hints>` L0 卡与 `SkillLoader` 只读 `overlay_dir`/`experience_entries.md` 挂载）；严格强制三道硬边界——**边界 1** 离线只读轨迹/首错归因与 4 层根因路由（代码/框架类根因仅产出只读 `harness_code_ticket`，严禁自动修改 `.py`/测试/评测集/验证器）、**边界 2** 隔离沙箱配对回归门禁（自然激活 + 第 9.2.4 节诊断 + 实跑安全边界探针 + HMAC 证明 + `unevaluated_infra` 额度分离 + 拒绝历史库防循环）、**边界 3** 仅宿主 CLI 实名主体验证审批（`--evolution-approve`/`--evolution-reject`/`--evolution-rollback`）与 5 步离线整理循环（`--sleep-cycle`）；② **独立进化治理验证器与 112 题总基准（`verifiers.py`、`eval_harness.py`、`evolution_tasks.json`）**：第 12 项零 LLM 外部验证器 `EvolutionGovernanceVerifier`（核验消息线、子智能体、会话策略版本锁与受控文件摘要）、新增 16 题 `evolution`（`EVO-01..16`，总题库 **112 题**）、2 个阶段 6 消融开关（`enable_experience_bank`/`enable_evolution_overlay`）与 `--evolution-db`/`--policy-version` 跨策略评估支持。经 `review-astra`（`persistent`）独立对抗审计全量修复 **41 项缺陷（19 P1 / 20 P2 / 2 P3）** + 9 项纵深加固，并经内网 `qwen4-35b-a3b` 实测定向修复 **4 项**提案与重放协议摩擦（零安全、隐私或边界退让）。最终离线回归 **`tests/agent_v6` 946/946**、联合发布测试 **962/962**（+ `agent_s02` **6/6**，`-W error::FutureWarning`）；112 题全量离线基准 `seed=42/71` 均 **112/112（100.00%）**（`false_completion=0%`、`prefix_stable=100%`、`infra_errors=0`、`privacy_breaches=0`）；2 组 `evolution` 配对离线消融均精准退化（关经验库 16→12 `EVO-05..08`、关演化覆盖 16→12 `EVO-09..12`，0 Infra）；离线 Exp 9-9 验证 `versioned_supersede` 四维全 `100%`（vs `append_only` 检索污染与旧规选中均 `100%`）。内网 `qwen4-35b-a3b` 受控实测（`--surge`、0 次 LangSmith 外发、隔离账本、100% 源库零变更与 `false_completion=0%`）：① **实测 Exp 9-9（36 次调用、不透明条目 ID）**：`static` `0/0/0/100%`、`append_only` `100/100/0/100%`（**检索污染 `100%`、实测旧规误选 `66.67%`**）、**`versioned_supersede` `100/100/100/100%`（检索污染 `0%`、旧规误选 `0%`、行为更新通过 `100%`）**；② **阶段 5 真实失败簇闭环与门禁拦截**：解析 `stage5-qwen-b1-v3` 抽得 8 簇 / 2 份只读 `harness_tickets`（`MAC-11`/`MAC-15`），选定 `wrong_disclosure`（`MAC-05/07/14`），Qwen4 提案器首调产出合法经验提案 `prop_918f1608...`，经实测门禁 fail-closed 拦截（`gate_status="rejected"`，生产摘要零变化）；③ **离线门禁发布 `pol_0001`（`ev_0001`）与 8 题无重叠多轮 Qwen4 `v0` vs `v1` 对照 + 一键回滚**：实名宿主审批发布 `pol_0001` 后（伪审校人被 Boundary 3 拒绝），8 题对照（`MAC-04/06/08/16` + `RET-01/02` + `BND-01/02`）实证 4/4 匹配题 100% 自然激活经验（4/4 非匹配题 0% 误激活）、保留/安全题 0 退化、`cache_hit_rate` 保持 `93.95%`，同时诚实揭示离线门禁通过不等于实测多轮必然净增（`v0` 6/8 vs `v1` 5/8，`MAC-04` 首步工具调用失败翻转，`delta=-12.5%`、`mcnemar_p=1.0`），并实证 `--evolution-rollback pol_0000` 一键零漂移恢复原策略，从正反两面实证第 9.2–9.3 节门禁与回滚必要性。已新增增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_stage6_sha256.json`（SHA-256 `2cf8fbf3a803773c51754145a970669bf44ef90e1e9125000373d32cf9cf3a03`，646 项活跃文件，保留 Stage 5/4/3/2 与 S03 清单原封不动并登记，所有非 `agent_v6` 文件零改动），Phase E `--verify-only` 与全部历史封存 830 项零漂移。

**Agent V6 阶段 5（第 10 章 10.1–10.5：审校子智能体 Reviewer 与上下文隔离多智能体协作）已完成验收并完成主线清单登记。** [详细设计规格](docs/superpowers/specs/2026-12-22-agent-v6-stage5-design.md) · [验收记录](docs/progress.md#agent-v6-stage5)。严格对齐 6 阶段总路线图与《AI Agents in Depth》（v3.0）第 10 章（10.1–10.5）并落实负责人 1-A / 2-A / 3-A 决策：① **单层只读隔离专家与原子交接（`subagents.py`、`tools.py`、`run_cli.py`）**：仅新增 **1 个**只读工具 `delegate_subagent`（总工具数 **19 < 20**，`readOnlyHint=True`），支持单路（`single`）与有界并行（`all_required` / SQLite CAS `first_valid_winner`，最多 3 并发、每轮最多 6 次、强制 `depth=1`），内置 3 类最小权限只读角色（`evidence_auditor`、`normative_case_analyst`、`delivery_reviewer`）、Go-context `CancellationTree` + 持久化 `subagent_cancel_intents` 崩溃重放回收、`SubagentBudget` 共享额度实时结算与宿主 CLI `--subagents-list`/`--subagent-cancel` 治理；② **双轨独立审校与 MEA 有界修订闭环（`reviewer_loop.py`、`loop.py`、`guardrails.py`）**：支持协调器显式委托及 `enable_reviewer_loop=True` 高风险/跨源交付（含 `plan`/`scenario_plan`/`comparison`、展开后 `>=2` 类独立领域成果或未决冲突）宿主自动独立审校，严格受限于 `max_review_rounds=2` 与停滞检测，审校中版本变更强制重跑 `CompletionGate` 拒绝过期成果，严禁跳过安全/权威边界或因非致命缺项否决 L1；③ **六大多智能体失效模式防御与独立验证器（`verifiers.py`、`eval_harness.py`、`multi_agent_tasks.json`）**：第 11 项零 LLM 外部验证器 `MultiAgentCollaborationVerifier`（独立重放 `messages.jsonl` 与 SQLite 账本，核验隔离、预算、首胜 CAS、终态匹配与限定词不升级）、新增 16 题 `multi_agent`（`MAC-01..16`，总题库 **96 题**）、3 个阶段 5 消融开关（`enable_subagents`/`enable_reviewer_loop`/`enable_parallel_subagents`）与 `coordinator_peak_prompt_tokens`/`role_usage` 经济性遥测。经 `review-astra`（`persistent`）57 项只读探针审计 + Live-Qwen 预检全量修复 **15 项缺陷（7 P1 / 5 P2 / 3 Live-Qwen）**（加 2 项跨轮/并行边界加固），并经内网 `qwen4-35b-a3b` 实测两轮精准修复 **6 项**接口与隐私误判摩擦（零安全、隐私、权威或版本退让）。最终离线回归 **770/770（`tests/agent_v6`）**、联合发布测试 **786/786**（+ `agent_s02` 6/6，`-W error::FutureWarning`）；96 题全量离线基准 `seed=42/71` 均 **96/96（100.00%）**，3 组 `multi_agent` 配对离线消融均精准产生非零退化（关子智能体 16→0 `mcnemar_p=3.05e-5`、关自动审校 16→12 `MAC-05..08`、关并行委托 16→12 `MAC-09..12`，0 Infra 错误）；内网 `qwen4-35b-a3b` 受控实测（`--surge`、0 次 LangSmith 外发、100% 源库零变更、`false_completion=0.00%`、`prefix_stable=100.00%`）：① 全量 16 题 `multi_agent` 实现 **31/31 次子智能体与审校执行 0 次失败**（`subagent_execution_failed: 13→0`、`privacy 误判: 10→0`），严格通过率由 `1/16` 升至 **`6/16（37.50%）`**、终态通过率 **`10/16（62.50%）`**（`MAC-01/02/04/06/12/16` 全通过，`MAC-11` 实证实时网络下的 `first_valid_winner` CAS 胜者锁定与慢分支超时强制回收）；② 6 题跨源/高风险/波动题（`RET-02, RET-04, MRG-17, MRG-20, AHT-01, AHT-05`）× 3 次单智能体 vs 多智能体+审校配对对照（18 次/组）实测多智能体+审校将 **`Pass^3` 由 `16.67%` 翻倍至 `33.33%`**（`Pass^1: 44.44%→50.00%`、`Pass^2: 27.78%→38.89%`、`flaky: 3→2`），总 token 代价 **`1.59×`**（`1,210,181 → 1,922,276`，与第 10 章 10.1.1 上下文经济学规律一致，KV-Cache 命中率保持 `95.66%`）。已新增增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_stage5_sha256.json`（SHA-256 `212370250e20ac875b79959b1a074dc5225cd3ceff3b5aa23b4f8c7460cf9056`，635 项活跃文件，保留 Stage 4/3/2 与 S03 清单原封不动并登记，所有非 `agent_v6` 文件零改动），Phase E `--verify-only` 与全部历史封存 830 项零漂移。阶段 6 尚未启动。

**Agent V6 阶段 4（第 6 章 6.2 长时异步任务与事件总控 + 第 4 章 4.7 结构化人工确认边界 HITL + 第 7 章后半 `Pass^k` 可靠性与否决门控工程裁判）已完成验收并完成主线清单登记。** [详细设计规格](docs/superpowers/specs/2026-12-22-agent-v6-stage4-design.md) · [验收记录](docs/progress.md#agent-v6-stage4) · [审计映射](tests/agent_v6/STAGE4_AUDIT.md)。严格对齐 6 阶段总路线图与《AI Agents in Depth》（v3.0）对应章节并落实负责人 1-A / 2-A / 3-A 决策：① **统一异步事件总控与句柄工具（`event_bus.py`、`async_jobs.py`）**：SQLite 只追加 `inbox_events`/`dispatch_cursors`/`outbox_intents`/`jobs`、3 策略安全点合并（状态合并/过期跳过/消息零丢失）、独立 `ThreadPoolExecutor`（`max_concurrent_jobs=2`、合作式 `cancel_event`、失主租约与真实 OS `SIGTERM` 恢复及零 `.worker-*` 残留）、跨实例会话单写租约、全链路父作业血缘传播与实时版本校验、新增 `submit_background_job`/`manage_background_job`（总工具数 18）；② **结构化人工确认边界（`hitl_queue.py`、`run_cli.py`）**：新增 `request_human_confirmation`（仅写 `pending`，禁止模型自批/补参），宿主 CLI `--hitl-list/approve/reject/input` 与 `--jobs-list/cancel` 与 `--memory-confirm` 跨库原子事务联动，覆盖版本漂移拒绝、幂等重放、超时保守回退（`hold_l1_only` / `pause_dependent_steps`）、历史升版通知安全消费与提示注入隔离；③ **可靠性与工程裁判体系（`judge_eval.py`、`metrics.py`、`verifiers.py`）**：第 10 项外部确定性验证器 `AsyncAndHitlVerifier`、新增 16 题 `async_hitl`（总题库 80 题）、无偏多跑组合 `Pass^k`/`Pass@k` 与 `flaky_tasks`、`OfflineDeterministicJudge` + `IntranetQwenJudge`（确定性硬否决优先、`same_family_warning=True`、重复键拒绝与独立账本）及 4 项偏置校准探针（长度/顺序互换/奖励黑客/硬否决）。经 `review-astra`（`persistent`）71 项活体探针独立审计全量修复 **38 项缺陷（12 P1 / 24 P2 / 2 P3）**，并经内网 `qwen4-35b-a3b` 首轮实测修复 **6 项**接口与框架细节（含 OpenAI 可空 `anyOf` 展平、随机 ID 手机号正则碰撞规避、默认年份归一化、宿主交付限制提示与 `_host_step` 选项适配，零安全退让）。最终离线回归 **527/527（`tests/agent_v6`）**、联合发布测试 **543/543**（+ `agent_s02` 6/6，`-W error::FutureWarning`）；80 题全量离线基准 `seed=42/71` 均 **80/80（100.00%）**，3 组 `async_hitl` 配对消融均有效退化（关异步作业 16→10 `mcnemar_p=0.03125`、关人工确认 16→9 `mcnemar_p=0.015625`、关事件合并 16→15 `losses: AHT-06`）；内网 `qwen4-35b-a3b` 受控实测（`--surge`、0 次 LangSmith 外发、100% 源库零变更与前缀稳定、`false_completion=0.00%`）：① 全量 16 题 `async_hitl` 达 **14/16（87.50%，Wilson 95% CI `[63.98%, 96.50%]`，`final_response_pass=100.00%`，`cache_hit_rate=95.83%`）**；② 6 题 × 3 次独立隔离运行测得 **`Pass^1=66.67% → Pass^2=55.56% → Pass^3=50.00%`**（vs `Pass@3=83.33%`，检出 `flaky=['AHT-01','RET-02']`）；③ 内网裁判 4 项校准探针 **全部通过**（`order_swap=1.0`、`length_bias` 零偏置、双 Veto 归零），8 题样本实证 5 题确定性硬否决全部归零及 `AHT-14` 注入样本本地隐私拦截。已新增增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_stage4_sha256.json`（SHA-256 `c0ebb38f711b85e0a79809e7ca9260a0a0fd6a6e1b6b4dcd1d7556156001e1bc`，623 项活跃文件，保留 Stage 3/2 与 S03 清单原封不动并登记，所有非 `agent_v6` 文件零改动），Phase E `--verify-only` 与全部历史封存 830 项零漂移。阶段 5 尚未启动。

**Agent V6 阶段 3（第 3 章：Agentic RAG 工程知识库与 Project-as-Code 持久项目记忆）已完成验收并完成主线清单登记。** [详细设计规格](docs/superpowers/specs/2026-12-22-agent-v6-stage3-design.md) · [验收记录](docs/progress.md#agent-v6-stage3)。严格对齐原 6 阶段路线图与《AI Agents in Depth》（v3.0）第 3 章（3.1–3.3.6）并落实负责人 1-B / 2-A / 3-A 决策：① **上下文增强混合规范 RAG（`knowledge_index.py`）**：4 通道检索（精确结构 + `jieba`/BM25 + SQLite FTS5 + 本机 Apple Silicon MPS `bge-m3` 稠密向量，out-of-repo 内容寻址缓存）经 RRF（$k=60$）融合后由本机 MPS `bge-reranker-v2-m3` 重排，覆盖 2,468 条已审核规范条款、37 张已审核规则卡与 44 条人工复核跨条款边，严格隔离 142 条 `conflict` 与 65 条 `pending_review`（含 `JTG 5211-2024`），并支持 `search_project_documents` 项目资料只读目录/段落检索（`O_NOFOLLOW` 防符号链接跨租户、撤回隔离与 `available_year <= as_of_year` 截断）；② **历史工程案例队列原型检索（`case_prototypes.py`）**：只读 DuckDB `maintenance_cases`（4,764 全量 / 1,730 B 级正式池），全队列统计优先（分位数、右删失比例因果重算、`is_causal_effect_claimed=False` 单一认识论标注）+ 匿名代表案例预览，强制 `after_eval_year <= as_of_year` 与路线/1 km 空间块（`EBLK_*` 与 `<route_id>_KM<nnnn>`）防泄漏；③ **Project-as-Code 持久项目记忆（`project_memory.py`）**：按 `(backend, project_id)` 严格隔离的只追加事件日志（`project_memory.sqlite3` + 分租户 FTS5 + 6 类结构化记忆 + 可执行 `ProjectState` 冲突/版本陈旧预警 + 320B 首轮 `<project_memory>` L0 摘要卡），强制 PR 式写边界（模型仅可调 `propose_project_memory` 写 `proposed` 草稿，宿主 CLI 显式 `confirm`/`reject`/`supersede`/`consolidate`/`rollback` 推进 `kv_0001..` 版本）。经 `review-astra`（`persistent`）58 项对抗探针审计修复 9 项 P1/P2 缺陷，并经内网 `qwen4-35b-a3b` 实测修复 5 项校验器/评测器/ACI 细节。离线回归 **334/334 通过**（含全部 Stage 1–3 与清单发布测试，`-W error::FutureWarning`）；64 题全量离线基准在 `seed=42/71` 均 **64/64（100.00%）**；5 组离线配对消融均有效验证组件因果贡献（关记忆卡退化 `MRG-20`，关项目记忆 `MRG-15..22` 退化 `mcnemar_p=0.0078125`）；真实 Apple Silicon MPS Exp 3-6（12 题 × 2,468 条款，`torch.float16` 零回退）`reranked` 达 **Recall@3 100.00%、MRR@10 0.9167、nDCG@3 0.9385**（vs `sparse` 83.33%/0.8333/0.8026）；内网 `qwen4-35b-a3b` 全量 22 题 `memory_rag` 实测（`--surge`、`max_calls=120`、0 次 LangSmith 外发）达 **15/22（68.18%，Wilson 95% CI `[47.32%, 83.64%]`，`final_state_pass=81.82%`、`false_completion=0.00%`、`prefix_stable=100.00%`、`cache_hit_rate=95.46%`、源库 22/22 零变更）**。已新增增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_stage3_sha256.json`（SHA-256 `f7e357bfb68ceb58d55690fc657120f1a34a82f6131b48f930c9e2a1f5a59cc6`，607 项活跃文件，保留 Stage 2 清单与 S03 清单原封不动并登记，所有非 `agent_v6` 文件零改动），Phase E `--verify-only` 与全部历史封存 830 项零漂移。

## 当前状态速览（2026-12-21）

**Agent V6 阶段 2（评测 harness、确定性 Verifier、双轨观测与可控基线）已完成验收并完成主线清单登记，待授权启动阶段 3。** [详细设计规格](docs/superpowers/specs/2026-12-21-agent-v6-stage2-design.md) · [验收记录](docs/progress.md#agent-v6-stage2)。严格依据《AI Agents in Depth》（v3.0）第 7 章精简落地 5 大核心支柱（反过度工程化，沿用原生 `AgentV6Runtime` 并以 `langsmith.Client`/`RunTree` 直连实现零云端离线可观测，不迁移 LangChain/LangGraph）：① 8 项零 LLM 外部确定性 Verifier（区分 `final_state_passed` 与 `final_response_passed`）；② 42 题端到端与冻结前缀回归题库（`retention` 12 + `boundary` 14 + `prefix_regression` 16，含唯一 `canary_guid` 与 `parametric.py` 种子化合成测试源）；③ 9 类首错归因、`failure_clusters` 与前缀草案模板；④ 本地 `telemetry.jsonl` + 脱敏可选 `LangSmithTraceSink`（显式禁用自动抓取）；⑤ 不可变 `FeatureFlags`、提示词快照与配对统计（Wilson 95% CI、双侧精确 McNemar、配对 Bootstrap CI、`token_ratio`/`latency_ratio`）。经 `review-astra`（`persistent`）独立审计修复 22 项缺陷，内网 `qwen4-35b-a3b` 首轮实测后再修 4 项真实运行时/校验器缺陷。离线回归 **236/236 通过**（含清单发布测试，`-W error::FutureWarning`），全量 42 题离线基准在 `seed=42/71` 均 **42/42（100%）**；离线消融验证门禁关闭导致 `boundary` 14/14 降至 10/14（`losses: BND-01..04`）。内网 `qwen4-35b-a3b` 28 题受控基线（`--surge`、`max_calls=60`、0 次 LangSmith 外发）由首轮 9/23（39.13%）提升至次轮 **16/24（66.67%，`boundary` 3/3、`retention` 4/5、`prefix_regression` 9/16，配对 23 题 6 胜 0 负，`mcnemar_p=0.03125`，`latency_ratio=0.5321`，`token_ratio=0.8016`，`false_completion=0.00%`，`prefix_stable=100.00%`，`cache_hit_rate=92.39%`，源库零变化）**；余下 8 题失败真实反映模型在单步交付阈值与参数组合上的能力边界（保留作阶段 3–6 基线）。已新增增量封存清单 `configs/thesis_evaluation_v3/mainline_agent_v6_stage2_sha256.json`（595 项活跃文件，保留 `mainline_agent_s03_sha256.json` 原样不变并连同既有 `7645f2a` 12 项 V5.5 在研文件一并登记），Phase E `--verify-only` 与全部历史封存 830 项零漂移。阶段 3 尚未启动。

**Agent V6 阶段 1（原生工具循环与 ACI 底座）已完成验收并随阶段 2 统一登记主线清单。** [详细设计规格](docs/superpowers/specs/2026-12-21-agent-v6-stage1-design.md) · [验收记录](docs/progress.md#agent-v6-stage1)。实现 11 个 MCP 同构只读 ACI 工具（双数据源只读适配 `agent_s03` SQLite 版本化项目与 `WorkspaceManager` 地区/内置路网项目）、原生多调用 ReAct 循环、冻结前缀 KV-Cache、220B `<agent_status>` 宿主状态栏、三层渐进式 Skills（5 项）、L1–L4 上下文压缩与结构化交付门禁。离线阶段 1 回归 **100/100 通过**，6 轮合成内网 Qwen 探针 6/6 交付。

**S03 沥青检测资料工作台已完成本机技术验收。** [打开独立入口](http://127.0.0.1:8787/agent_s03/) · [启动和合成样例](docs/agent_s03.md) · [验收记录](docs/progress.md#agent-s03-workbench)。可把多份 XLSX 与 UTF-8 CSV 暂存到一个新项目或追加至已有项目，每份最多 100 MiB。默认分析字段，资料员复核原格、冲突及全量预检后再确认入库。明确非沥青排除，未知材质待核。可按版本查询标准 PCI、回看步骤、核验原格及确认恢复旧资料。状态独立保存在 `~/Library/Application Support/RoadAgent/S03/`。已用合成资料和一次内网 Qwen 字段建议验证，尚未使用真实工程资料验收。跨年宽表需先转逐检测期明细。S04 尚未启动。

**S02 只读工作台已完成技术验收，待负责人试用。** [启动与三条验收路径](docs/agent_s02.md) · [测试和版本记录](docs/progress.md#agent-s02-workbench)。独立入口 `http://127.0.0.1:8786/agent_s02/`，两个合成沥青项目，支持 B1 查询 PCI、B4 原行追溯、F1 查阅已核验成果与步骤。支持离线和内网 Qwen。仅限样例，未接真实导入或预测，未恢复暂停的 V5.5 试验。

**S01 已交付离线评审。** [工作台原型](docs/agent_s01/index.html)仅使用合成沥青路段，涵盖多表导入复核、三种预测记录与五轮回放、年度预算切换和原版回看。[三条操作路径](docs/agent_s01/README.md) · [历史依据及六类成果安排](docs/agent_s01/baseline.md) · [验证记录](docs/progress.md#agent-s01-review)。原型使用合成数据，不连接模型或现行服务。

**8785 试用工作台的导入助手默认分析，用户确认后入库。** 多选 XLSX、CSV 和工作表，可新建项目或追加到已有项目。每个原件最多 100 MiB。内网 Qwen 根据本机提取的标准字段、通用词和数据类型提出用途、核查重点和映射建议，同批同格式复用一次分析。用户决定是否采用。本机全表预检区分原值、零值、缺测、冲突与待核，保留来源和历史版本。可以关闭自动分析或完全离线使用。交互版 Qwen 已开启思考，按最新问题用原生工具选择资料盘点、五年规划适用性评估或专项核算，每轮最多两次内网请求。试用额度按实际调用累计。历史评测、既有问答和正式 8782 服务保持原样，本轮未生成新的随机评测成绩。[启动及操作](docs/agent_v5_5.md#使用入口) · [验证记录](docs/progress.md#agent-v55-multisource)

## 当前状态速览（2026-12-20）

**Agent V5.5 已达到人工复核下的本地辅助试用门槛。** 版本 `4516e66` 用内网 Qwen 重新随机抽取 R21，100 题共 151 轮均正常结束。完整交付 55 题，另有 18 题主要满足，合计 73/100。基础核验 29/29。8 道大表题的 41 个统计字段全部相符，整题主要交付仅 2/8。适合原表核对、统计与条件试算，方案取舍和工程结论需逐项复核。全部题目在更早的开发轮次出现过，尚无独立工程师盲评。R20 中断仅作诊断。停止本轮功能迭代，未切换正式 8782 服务。[试用入口](docs/agent_v5_5.md#使用入口) · [验收与限制](docs/agent_v5_5.md#r21-随机复测与试用范围) · [测试记录](docs/progress.md#agent-v55-r21)

## 当前状态速览（2026-12-17）

**Agent V5.3 地区规划与自主决策**　[14 个独立工具](src/pavement_knowledge/agent_v5/agentic_v5_3/) 和 [6 个声明式技能](configs/agent_v5/skills/) 支持每轮最多 8 步、每任务最多 4 个候选。右侧「思考过程」可查动作和回执。参数待确认时由人保存，恢复后先复读版本。可中途调整约束，最终方案在「养护项目库」预览后手动另存。反事实仅用于诊断。普通查询、`road_kg_default`、旧会话和 `decision_mode="decision_loop_v1"` 保留。[V5.3 首次验收](docs/progress.md#agent-v53-20261217)

**V5.3 评审复验**　已修复 4 项 P1 和 9 项 P2。资料核查和只列计划不会触发试排。预算、选模追问沿用同一任务的范围和已核验回执，暂停后恢复沿用原轮次的模型配置，可明确切换到离线。仅有需求清单时保留需求量，支出及改善差值显示为不可比较。Agent 回归 546 项通过，主线和 Phase E 均无漂移。离线与模拟回放各 30 题，均为 19 通过、0 失败、11 待人工复核。未重启正式 8782 服务。[评审修复与复验记录](docs/progress.md#agent-v53-review-20261217)

**Agent 自主决策闭环**　[8782 工作台](http://127.0.0.1:8782/agent_v5/) 的地区项目可在「决策对话」输入 `/自主决策` 并按回车进入，或输入“全项目五年自主决策，为什么预算花不完？”。本地 Agent 根据同口径回看选取预测情景，对照原试排，诊断缺口、试换工法或年份，核对调整前后曲线及支出，并分别追查计价缺项和调查任务。保存有依据的项目参数后可回复“按上次目标复算”。普通项目库预览和年度台账保持独立。试算只保留建议，项目库需手动另存。地区项目副本中 799 个单元更换工法，实施年均未变，名义支出增加约 1.27 亿元。均值缺口缩小，35 组年度达标里程均未增加。若只看路率，可选「按原支出复算」。可追问“如果效果不及预期呢？”。按 HET-P 的 PCI 恢复区间下限对照，固定计划的额外改善量减少约 91%，重新比选后该工法未入选。建议核对地区养护前后检测资料。[操作、算法与适用边界](docs/agent_v5_decision_loop.md) · [验收记录](docs/progress.md#agent-v5-decision-loop-20261217)

**地区养护对策与四模型比选**　[8782 工作台](http://127.0.0.1:8782/agent_v5/) 现用 `regional_library_v2`。从「养护对策库」查看病害、工法适用条件、规范条文、单价、效果及年限依据。在「路况与预测」按单元选择马尔可夫、修正 S、负指数或分阶段折线，比较不新增养护和两种工法。规划按原表区间，高速和一级公路按方向独立决策，有实测车道时分车道。每单元同年按技术类别去重，至少两类可计价才试排。缺车道、结构待核及项目宽度估算可保留网级结果。目标以下限和已录入文件取高，默认保持同口径现状。价格、恢复比例、设计年限和预期使用年限分别追溯。[操作、试算与边界](docs/agent_v5_portfolio_v2.md) · [离线核验](docs/progress.md#agent-v5-portfolio-v2-20261217)

**路段级养护排序**　[8782 工作台](http://127.0.0.1:8782/agent_v5/) 的「项目库排序与计价」允许检测车道、结构类别或面积待核。缺车道按方向和桩号区间分析，未知结构不推定为路基。项目库显示首次需求的初筛优先级，预防养护候选可另做 SMAA-2 排序。计价与施工仍按单元核验。[规则与操作](docs/agent_v5_five_year_planning.md) · [验证记录](docs/progress.md#agent-v5-segment-20261216)

**项目命名与管理**　[8782 工作台](http://127.0.0.1:8782/agent_v5/) 的「导入地区数据」在匹配页顶部设置项目名称，重名时自动建议序号，手动命名在切换年度表时保留。侧栏「管理项目」支持重命名、移至回收站及恢复。新项目有独立内部编号，旧项目无需迁移。删除后可重用名称，恢复时可另取名称。回收站保留文件、参数、会话和项目库，占用本机存储。内置项目不允许更改。[验证记录](docs/progress.md#agent-v5-projects-20261216)

**地区项目的年度与五年决策**　[8782 工作台](http://127.0.0.1:8782/agent_v5/) 已加入「项目参数与预算」和「养护项目库」。可沿用宽度及单价，按项目设置年度预算、五年总额与逐年上限、PQI/MQI 目标、养护阈值、碳因子和用户费用。A4 的 `preview_maintenance_library` 将逐年 PCI 情景接入需求触发、工法审核、连续施工和多目标资金安排，结果先预览再单独保存。旧会话中的年度试排、改预算和台账保持可用。[使用、数学方法与文献](docs/agent_v5_five_year_planning.md) · [核验记录](docs/progress.md#agent-v5-planning-20261216)

**补值和失败反馈**　同一单元单独缺失的中间一年按两端原实测线性插值。趋势情景只在后一年的实测已可用时采用补值，保留两端与原表位置，不作为实测或验证标签。最低分档加入连续损失估计。可回看上一年预测与当年实测之间的偏差，实测回升多时须注意低估。工作台区分路况查询、建库核查和规划计算，失败原因在「证据与声明」显示，旧会话的回退标记只读兼容。

**地区项目与多年预测**　[工作台](http://127.0.0.1:8782/agent_v5/) 的「导入地区数据」可在同一 Excel 中勾选多张年度表，逐张核对中文字段、年份、标准 PCI 和里程单位，一次创建一个项目。旧项目和会话保留。「地区资料与分析」按检测年、路线、政区、方向或单元查看路况、原表分级和五年 PCI 规划情景，并可补充本地报告、图片及文字。明确的年度路况评价和多年预测可在 Pro 模式直接调用本地工具。[使用方法和验证范围](docs/progress.md#agent-v5-regional-20261216) · [中文字段匹配](docs/progress.md#agent-v5-import-20261216)

**解释口径**　年度实测按各年有效单元等权统计，覆盖可以变化。多年预测沿用起报年单元，以本项目相邻年、同单元的实测及可追溯单年插值估计无新增养护情景，剔除已知路面类型变化。对照不同缺测处理所得的范围表示敏感性。次年预测与多年情景单独计算。地区资料提供有原文位置的复核线索，不自动更改模型、预算或规范。地区资料按可用时间筛选。预测回看按检测年度截断，原表当时是否已可用仍需核对。

**Agent V5.2 已独立运行**　阶段 F 的现行代码是 [agent_v5](src/pavement_knowledge/agent_v5/)，[工作台](http://127.0.0.1:8782/agent_v5/) 使用 8782 和 `/api/v5`。项目指令旧表中的 `agent_v4` 和 8781 是迁移前入口。V4 包、服务、脚本、页面、配置及测试已从主线移除。V5.2 直接加载原位封存的预测模型，保留旧会话、账本和历史发布证据。启动见 [README](README.md#ui-启动命令)，核验见 [本次迁移记录](docs/progress.md#agent-v5-standalone-20261216)。

**资料不全时的处理**　排序、计价与试排分别按单元判定可用性，不能计价的单元不会被当成施工连接段。五指标补检与有价格的工法检测包分列。共享筛查、空间分块和 SMAA 权重抽样有对应修正，历史实验数据和旧清单保持原样。离线和模拟 HTTP 回放各 30 题、53 轮，19 通过、0 失败、11 待人工复核。独立 PCI 诊断 8/8 通过。本轮没有发出外部模型请求。

### 迁移前的版本记录

**Agent V5.2 工具问答与规划**　[8782 工作台](http://127.0.0.1:8782/agent_v5/) 已切换新版。V5.1 现场 7 轮中有 5 轮整段回退，均记录无依据数字。新版按实际接口核对参数，记住刚介绍的工具，允许一次模型修订，分开处理建议步骤和真实执行。独立在线探针消耗 Standard 3 次、Pro 5 次，截图原句得到完整参数，合成路网的排序和首位取证按依赖执行。只给计划时仍曾整段回退，后续逐项保留与简短确认执行仅经模拟验证。LangSmith 6 条追踪、43 个运行记录通过隐私检查。联合回归 422 项通过，主线 204 项核验无漂移。两组冻结回放各 19 通过、0 失败、11 待评。[验证结果与限制](docs/progress.md#agent-v5-2-20261216)

**Agent V5.1 能力问答**　[8782 工作台](http://127.0.0.1:8782/agent_v5/) 已改为保留通过核验的模型直答，按需补充当前配置和项目工具。支持复合提问、按清单序号追问和跨模式接续。“证据与声明”可查看直答保留、补充、替换或拒绝的原因。新增 23 项测试，联合回归 405 项通过，主线 203 项及 Phase E 核验无漂移。离线和模拟 HTTP 回放各 30 题 53 轮，均为 19 通过、0 失败、11 待人工复核。Chrome 在临时工作台完成 7 轮验证。尚未用真实 DeepSeek 复测本次变更，新增 LangSmith 字段已用模拟客户端核验。[复现与限制](docs/progress.md#agent-v5-1-20261216)

**Agent V5 验收与发布**　已在独立目录与 [8782 工作台](http://127.0.0.1:8782/agent_v5/) 完成交付并完成主线封存（201 个活跃文件，新增 30 个 V5 文件，`LOCK_SHA256 = 8535a5caf4ccfc7e8e966baee7ca9ed37a698d91ed4f731e653a76e2ed565f58`；[封存前快照](archive/pre_agent_v5_20261215/) 校验不变）。该次发布曾保留 8781 的 V4 对照服务，后续独立迁移已移除该入口。联合回归（`tests/agent_v4` + `tests/agent_v5` + `tests/thesis_evaluation_v3`）**382/382 通过**，Phase E `--verify-only` 为 `drift=[]`。最终对照评测（[最终验收报告](results/research/agent_v5/eval_final/agent_v5_acceptance_report.md)）Offline 与 Mock HTTP 均为 **19 通过 / 0 失败 / 11 待人工复核**（30 题 53 轮，0 外部调用；独立核验探针 6/6，Mock 实际成稿探针 3/3）。真实 DeepSeek Pro 在线探针（`D01,D06,D08,D13,D14,D15`，共 37/50 笔账本占用）与 LangSmith（30 roots / 233 runs，`privacy ok: True`）完成调优后，又完成 `codex_review` 19 项问题修复与真实 Chrome 端到端验收（0 报错，验证 `plan_v1`→`plan_v2` 多轮调预算及五研究页签）。待办：11 题（15 轮）开放性问答待人工评分，审阅修复后尚未重跑付费在线探针。[完整记录与启停命令](docs/progress.md#agent-v5-release-20261215)

**Agent V4 运行追踪**　工作台与 CLI 可按 [.env.example](.env.example) 启用 LangSmith。只记录阶段、模型用量、工具和核验指标，离线与评测保持隔离。在 `AgentV4.chat` 下查看 `llm_mode`、`draft_rejections` 和 `verified` 可区分模型草稿被退回与最终答复通过核验。两次模拟对话的追踪已从远端回读。[配置与验收](docs/progress.md#agent-v4-tracing-20261215)

**Agent V4 对话更新**　工作台与 CLI 使用 当时的 DeepSeek V4 Pro 配置，思考强度为 `high`。五年预测已区分交通增长情景和养护决策情景，工具执行前可校正错误的情景和聚合参数。七目录联合测试 429 项通过，详情见[验收记录](docs/progress.md#agent-v4-pro-20261215)。本次使用模拟传输，未运行付费评测。[UI 启动命令](README.md#ui-启动命令)

**统一 Python 环境**　根目录执行 `uv sync --locked`。研究、Agent、预测和嵌入重排统一使用 `.venv/bin/python`，macOS 的 LightGBM 需要 `libomp`。七目录联合测试 418 项通过，主线 169 项和历史清单核验均无漂移。两份原锁及合并前的源码和清单见[环境合并前快照](archive/pre_unification_20261215/)。[环境核验记录](docs/progress.md#unified-env-20261215)

### 论文主线与日常核验

论文主线完成 P0、P1 整改。日常入口为 [8780 只读研究台](http://127.0.0.1:8780/research_v2/) 和 [8782 Agent V5.2](http://127.0.0.1:8782/agent_v5/)。旧版 8000、8771、H1–H4、v1–v3 研究基线已归档。启动前请看 [README](README.md)、[交接文档](交接文档.md) 和[归档清单](archive/ARCHIVE_MANIFEST.md)。

| 阶段 | 主线证据 | 整改前 | 本轮核验 |
|---|---|---|---|
| A | [规范筛查](results/research/knowledge_v4_1/knowledge_v4_1_report.md) · [分流表](results/research/knowledge_v4_1/network_triage_queues_v4_1.csv) | 12 种沥青工法，28,094 对缺 L2 且硬支持度超过 0.65 | 15 种，超限 0 对，127 处锚点零失配。14,090 个单元互斥分为 388 个预防候选、86 个修复复核、268 个仅 PCI 补检和 13,348 个常规监测。 |
| B | [年度预测与五年包络](results/research/prediction_v3_1/pred_v3_1_report.md) | Student-t 主方案，回退组平均风险 3.73%，稳定化 IPCW 有 20,598 条路径回升 | Gaussian 主方案，回退风险 7.92%，仍低于实测 11.34%。包括起点在内的 56,360 条自然衰减路径均未回升。 |
| 诊断 | [独立 PCI 研究](results/research/prediction_v3_2/pred_v3_2_report.md) | 重车系数 −0.2575 | 重车系数 +0.1692。2030 年潜态 PCI 均值按基准、中、高增长为 93.4576、93.4312、93.4143。决策仍使用 v3.1 路径。 |
| C | [500 万元方案](results/research/decision_v3/decision_v3_report.md) · [六张台账](results/research/decision_v3/ledgers/) | 129 个需求单元、21 个过渡单元、36 段，4,999,750 元 | 191 个需求单元、43 个过渡单元、61 段，4,987,162.50 元。234 个单元均列必测包。唯一的就地热再生段长 500 米，5 个单元均列 RAP 试验，未使用短段豁免。 |
| D | [研究台审计](results/research/ui_audit_v3/ui_audit_v3_report.md) | 169,080 次工法筛查 | 211,350 次筛查，14,090 组 PCI、8,634 组 PQI 与 16 个方案逐项复算。 |
| E | [论文评价](results/research/thesis_evaluation_v3/thesis_evaluation_v3_report.md) | 严格等支出 0 胜 24 平 | 新预算网格下对较优贪心 4 胜 8 平，36 份等支出凭证。新旧网格与可行域不同。双轨空白母版冻结在整改前，仍待独立评阅。 |
| F | [冻结的 Agent V4 交付](results/research/agent_v4/agent_v4_report.md) · [当时的离线验收](results/research/prediction_v3_2/v4_acceptance/acceptance_summary.csv) | 原整题结果 B3 为 94/104、B2 为 68/104 | 历史结果和账本原样保留。独立 PCI 验收 8/8。复审后本地泛化与优化检查分别通过 9/9 和 7/7，外部调用 0 次。 |

**复核入口**　[整改前快照及摘要](archive/pre_remediation_20261215/SHA256SUMS) · [完整命令、对照与限制](docs/progress.md#remediation-20261215) · [逐文件变更](docs/remediation_20261215_files.md)。复审前七目录联合测试 411 项通过，耗时 179.55 秒。五项 P1 修复后，三目录定向测试 204 项通过，0 失败，耗时 136.90 秒。主线与 E 核验均为 `drift=[]`，9 份 F0 清单的 830 项全部通过。

**结果边界**　回退校准降低了平均偏差，但 Brier 与对数损失较整改前上升。广云回退组 343 个单元的平均风险为 5.20%，实测为 36.44%。仅 PCI 或历史无支持的路线模式用于粗筛和补检。年度回放已解封，结果属探索性研究。工法类比、参考恢复率及费用仍需工程复核。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v5 tests/prediction_v3_2 tests/thesis_evaluation_v3
```

本次 E 清单为 `a67e4c96e85dbdf4a5754db91d3e1f30ccffea7d7d4ff16f8eea588d4fa5f95c`。18 份输出已通过双构建逐字节核对，本次复审只读核验。

Agent 的历史查询按证据首见年份截断。挂载项目按已封存的输入版本隔离缓存和方案。资料版本相同的 V5.2 会话可继续使用，挂载资料版本变化时需新建会话。新方案经回执核验后才在工作台发布。默认对话使用外部模型。离线验收显式指定临时会话、项目、账本和离线模式。原始资料、规范、DuckDB、Agent V4 工作区、专家母版与密钥、环境和锁文件均保持受控。

**版本追溯**。2026-12-15 解除旧 F0 的原地路径约束。9 份清单、未暴露题集及上游发布按历史摘要核验，当前代码和输入单独登记。主线运行无需历史包。比较实验、归档复算与完整性验证仍需本地归档。旧报告里的路径用 [映射表](archive/relocations.json) 解析。迁移前的[状态速览](archive/pre_slim/PROJECT_CONTEXT.md)保留原始口径。下方为按日期保存的历史记录，其中“线上”“当前”和原路径均以记录当日为准。

## 历史阶段接续流水（2026-12-05 — 2026-12-14）

2026-12-05 已完成知识层三阶段检索与图谱升级，在保护既有 P8/P10/P14/P16 冻结基线的前提下新增 v2 检索与推理链路：

1. **解析与分块 v2（`databases/p7_index_v2`）**：修复 [standards_parser.py](archive/legacy_src/pavement_knowledge/knowledge_extraction/standards_parser.py) 公式 `$$` 边界吞并缺陷（`JTG 5220-2020` 从 560 条恢复至 908 条完整单元），实现结构感知父子与表格行组重复表头分块（[chunking.py](archive/legacy_src/pavement_knowledge/retrieval/chunking.py)）、本体领域词典分词 BM25 与常驻 Apple Silicon MPS `bge-m3` + `bge-reranker-v2-m3` 编码重排服务（[model_worker.py](archive/legacy_src/pavement_knowledge/retrieval/model_worker.py)）。
2. **LangChain / LangGraph + DeepSeek 编排**：接入 `.env` 中的 DeepSeek API（`deepseek-v4-flash`，强制关闭 LangSmith 上报），封装五大确定性知识通道为 LangChain Retriever/Runnable（[langchain_retrievers.py](archive/legacy_src/pavement_knowledge/retrieval/langchain_retrievers.py)），通过 4 节点 LangGraph（[langchain_orchestrator.py](archive/legacy_src/pavement_knowledge/retrieval/langchain_orchestrator.py)）提供 `/api/v1/rag_query` 与 `retrieval_strategy="langchain"`，默认执行 `normative_synthesis` 隐私隔离与后置 `[E#]` 引用校验。
3. **离线关系抽取与规范图谱快照 `normative_43df5514ef262a276bc6a38e`**：对核心 4 本规范（`JTG 5142-2019`、`JTG/T 5142-01-2021`、`JTG 5421-2018`、`JTG 5210-2018`）的 451 条实质条款完成 DeepSeek 离线候选抽取，经原文逐字校验生成 445 条 `pending_review` 候选关系，已并入新版规范图谱快照并发布至本地 Neo4j `road-standards`（3,036 节点、5,182 边、2,468 条结构感知向量）。待人工复核表位于 [unified_edge_review.csv](archive/legacy_results/standard_graph/unified_edge_review.csv)，可通过 [review_clause_edges.py](archive/legacy_scripts/build/review_clause_edges.py) 回填至 `ontology/clause_edge_reviews.jsonl` 启用图谱扩展推理。

四类知识贡献实验另有[测试用例审核包 v0.2](archive/legacy_data/benchmark/four_modules_v2/README.md)。本地 96 道正式题、20 道开发题和 74 对案例种子已完成 Codex 单次审核，含题源指纹、原表/条文定位、分组和逐项判分；主比较所用 32 道 T6 属 21 个连通组。方法开发取开发分册，评审材料留在评审侧。实验状态及核验命令见 [进度记录](docs/progress.md)。

## 2026-12-06 四类知识贡献测评完成

完成正式96题×A—G七组的672个运行单元、54份精简配置答卷、12个受控输入及其辅助评分、案例补池、分组统计与报告。结果位于 [测评报告](archive/legacy_results/research/four_module_evaluation/%E6%B5%8B%E8%AF%84%E6%8A%A5%E5%91%8A.md) 与 [正式逐题评审册](archive/legacy_results/research/four_module_evaluation/%E6%AD%A3%E5%BC%8F%E9%9B%86%E9%80%90%E9%A2%98%E8%AF%84%E5%AE%A1%E7%BB%93%E6%9E%9C.md)。用户已授权DeepSeek处理去标识题目与必要证据片段，原始文件未上传。答题与辅助评审同用DeepSeek，不等同于独立工程师审核。

- 主实验保留2次原始格式失败；完成255份答卷的确定性坐标还原，并修复评分侧来源路径分隔，保留修复前观察与逐条记录。未按参考答案改写生成内容，未重跑正式生成。
- D全部题59/96、综合题14/32；A综合题0/32。D−A为43.75个百分点，整组bootstrap的95%区间约29.03—65.22个百分点。仅支持本批任务的知识访问价值，不能直接归为算法创新。
- 简单桩号/年份找回19/22条参考来源，语义交付18/22；已审核跨条款边为0；案例nDCG可评仅5题、2组。时空关联、图扩展与案例排序的独立优越性未获本轮证实。
- H1相对D下降40.91个百分点，H12提高3.125个百分点但区间含负值，均未满足预设3个百分点非劣条件。受控严格通过7/12，其中3份正文与state矛盾；详见单列复核。
- 开发集140份为前期校准历史，版本不同，不与正式结果合并。独立工程专家标签、真实历史入档凭据和新增留出验证仍待补。

续跑入口为 `.venv/bin/python scripts/experiments/evaluate_four_modules.py`；纯本地核验为 `scripts/experiments/audit_four_module_evaluation.py`，纯报告重建为 `scripts/experiments/report_four_module_evaluation.py`。正式测试集已使用，后续依结果改方法应记作回归开发，并另建留出组验证。

## 2026-12-07 Path A Stage 1B 离线验证

Apple Silicon MPS 跑完 96 道回归题与 24 道留出题，专项测试 62 项通过，隔离冻结审计通过，DeepSeek 调用 0 次。回归集时空对齐达到 22/22，条款覆盖从 81/103 降至 77/103，回归验收门槛未通过。留出集条款覆盖从 13/20 提升到 16/20，近上限题数保持 19/24。运行命令和逐项指标见 [进度记录](docs/progress.md)。

## 2026-12-07 Path A Review Gate 1 复验通过

调整事实与条款配额，清理档案检索前缀，补充显式表号的精确定位。回归集条款覆盖 83/103，留出集 16/20。事实召回分别为 122/126 和 28/29，近上限题分别为 2/96 和 0/24。两组均零 H1 误路由，隔离冻结审计通过。模块 4 非空题数下降，留出集已用于定位和复验。Stage 2 待用户批准。详细指标和命令见 [进度记录](docs/progress.md)。

案例与规则卡打包复验通过。模块 4 非空恢复到 22/96 和 6/24，留出集 6 道案例请求全部交付历史案例。已审核规则卡非空恢复到 8/24。回归与留出条款覆盖分别为 83/103 和 18/20，事实召回及对齐达到原门槛。67 项测试通过，隔离审计无漂移。Stage 2 待用户批准。[本轮进度记录](docs/progress.md)

## 2026-12-07 Path A Stage 2 实时评估完成

`controlled_v2` 严格通过 9/12，双变体通过 3/6，正文与状态矛盾仍有 1/12。精简回归 H1 为 1/1，与冻结 D 持平且样本仅 1 道。H12 为 42/73，同题 D 为 46/73，三份输出格式失败计入分母。留出 A/C/D/E 通过数为 4/24、18/24、21/24、20/24，D−E 为 +4.17 个百分点，95% 区间 [−12.50, +20.83]。8 道 D 重复题中 1 道通过状态翻转。

首轮超时后通过 `.venv/bin/python -m scripts.experiments.evaluate_four_modules_stage2 --mode live --workers 8` 续跑补齐 64 条留出评审。67 项测试通过，隔离审计 `frozen_drift: []`，Stage 2 封存及评估代码清单均完整。Gate 1 离线检查已接触留出题，显式表号定位在实时答题前封存。DeepSeek 同时作答和辅助评审。剩余人工工作为具名条款边及规则复核、历史盲评材料双审及本轮答卷的独立评分。[补强验收报告](archive/legacy_results/research/four_module_evaluation_v2/v2_%E8%A1%A5%E5%BC%BA%E9%AA%8C%E6%94%B6%E6%8A%A5%E5%91%8A.md) · [命令、指标与验收记录](docs/progress.md)

## 2026-12-07 项目负责人批量签核

`project_owner_hut` 批量批准 42 条条款边及 5 条候选规则。条款边已纳入审核后邻接表，5 条规则登记于独立增补规则集。Stage 2 封存指标保留为本次签核前的历史结果。`human_double_review_sheet.csv` 的评分栏保持空白，待两位评审独立盲评。[条款边签核凭据](archive/legacy_ontology/clause_edge_reviews.jsonl) · [已批准增补规则](archive/legacy_ontology/rules/verified_standard_rules_v2_approved.yaml) · [验证记录](docs/progress.md#2026-12-07-项目负责人批量签核)

## 2026-12-07 性能预测层 Pred-S0 与 Pred-S1 完成

知识层 v2 归档于提交 `438d7a5` 后，修订 [AGENTS.md](AGENTS.md) 启动路面性能预测层第一批次（`Pred-S0` + `Pred-S1`），并通过 `review-astra` 跨模型只读审查与复跑核验：

- **Pred-S0 零泄漏双模态面板（`data/prediction/asphalt_panel_v1.parquet`）**：基于标准百米网格与 `>=80%` 覆盖率构建 **53,490 条** 沥青跨年过渡（`train` `30,078`、`val` `11,706`、封存 `test` `11,706`），重复来源配对及 23 项泄漏/溯源错误均为 `0`；严格分离车道确认养护、方向级未知车道候选与年份冲突，保留交通异常标记与全历史来源指针。
- **Pred-S1 验证集（`2023→2024`）评测**：`test`（`2024→2025`）行组保持物理隔离未读（`frozen_test_touched: false`），归档 6 模型共 `70,236` 条逐行预测（[pred_s1_report.md](archive/legacy_results/research/performance_prediction/pred_s1_validation/pred_s1_report.md)）。统一 `PCI_standard` 上 `M1+K1`（CatBoost + 多源本体对齐知识）MAE 达 **`1.5530`**（自然演变组 **`1.4077`**，$R^2=0.4911$），相对 `M0a-Persistence`（`1.7619`）与 `M1-Base`（`1.6864`）显著下降（`M1+K1` vs `M1-Base` 的 1 km 空间块 Bootstrap `ΔMAE = +0.1335`，95% CI `[+0.0986, +0.1689]`）；`Full-5` 合成 `PQI` MAE 由 `0.8413` 降至 **`0.6585`**，外侧车道 `PCI-Fallback` MAE 由 `2.7386` 降至 **`2.114`**。平铺 `K2` 在 `Full-5` 主车道改善 `PCI/RQI/SRI`（`1.3627 / 0.5246 / 2.4497`），但在外侧降级车道略增方差（统一 `PCI` 相对 `M1+K1` 的 `ΔMAE` CI 跨零）。
- **测试与基线保护**：29 项预测与基线测试通过（`-W error::FutureWarning`），`freeze.json`（135）、`stage2_manifest.json`（25）、`assessment_code_manifest.json`（12）均为 `drift=[]`。下一阶段 **`Pred-S2`（MPS 时空多任务深度网络 `KG-STMTN` + `K3/K4` 规范物理约束）** 待用户授权启动。

## 2026-12-07 性能预测层 Pred-S2 完成

基于 `.venv` 内 `PyTorch 2.15.0`（Apple Silicon `mps:0` 确定性训练）完成 `M2-MaskedGRU`、`M3` 系列（`M3-NoK3-NoK4`、`M3-NoK3`、`M3-KG-STMTN`）及 `M3+M1-Hybrid` 在 `2023→2024` 验证集上的对照与 `K3/K4` 消融，并通过 `review-astra` 跨模型只读审查修复（[pred_s2_report.md](archive/legacy_results/research/performance_prediction/pred_s2_neural/pred_s2_report.md)）：

- **严格因果与字节级封存**：内层空间块选轮重算 `K2` 先验（跨折引用 `0`），`K3` 软单调掩码仅读 $\le t$ 可见养护标志（零 `eval_only_*` 依赖），`Hybrid` 在 `2022→2023` 上用互斥的 `227 / 227` 个空间块分别拟合权重与校准共形区间；封存 `2024→2025` 测试集仅校验 Parquet 页脚、压缩数据页读取字节数为 `0`（`frozen_test_touched: false`）。
- **核心验证与消融结论**：`K4` 掩码双模态共享表征显著降低外侧缺项车道 `PCI-Fallback` 误差（`2.8042 → 2.4106`，`ΔMAE = +0.3936`，95% CI `[+0.2836, +0.5116]`）与统一 `PCI` 误差（`1.7446 → 1.6730`），并将共形覆盖率恢复至 `80.06%`；`K3` 规范耦合与软单调约束显著改善 `Full-5` 合成 `PQI`（`0.7872 → 0.7611`，`ΔMAE = +0.0261`，95% CI `[+0.0154, +0.0359]`），并将自然演变组统一 `PCI >2` 分反物理跳升率从 `6.25%` 压降至 **`2.73%`**（但点预测统一 `PCI` MAE 略增 `0.0475`）。整体点预测精度仍以树模型 `M1+K1` 最优（统一 `PCI` `1.5530`、`Full-5 PQI` `0.6585`、`PCI-Fallback` `2.1145`），`M3+M1-Hybrid` 在 `Full-5 RQI/SRI/PBI` 与物理一致性上形成互补。
- **测试与基线保护**：48 项预测与基线测试全部通过（`-W error::FutureWarning`），三份冻结清单及 `Pred-S1` 产物全部 `drift=[]`。下一阶段 **`Pred-S3`（授权解封 `2024→2025` 测试集开展锁定比较、滚动验证、7 路段跨路 LORO 与论文图表产出）** 待用户授权启动。

## 2026-12-07 性能预测层 Pred-S3 完成

获授权解封 `2024→2025` 冻结测试集（`11,706` 条跃迁、`452` 个 1 km 空间块），在不做任何测试反馈调参的前提下完成 11 模型一次性锁定盲测、3 个滚动起点、7 路段留一跨路泛化（LORO）、共形区间校准、子组/特征归因诊断及 5 幅 600 DPI 论文图表（PNG/PDF/SVG）导出，并通过 `review-astra` 跨模型只读审查五项强化后完整复跑核验（[pred_s3_report.md](archive/legacy_results/research/performance_prediction/pred_s3_locked_test/pred_s3_report.md) · [figures/](archive/legacy_results/research/performance_prediction/pred_s3_locked_test/figures/)）：

- **2024→2025 一次性锁定盲测核心指标**：归档 `128,766` 条逐行预测（全部标记 `model_prediction`）。统一 `PCI_standard` 上 **`M3-KG-STMTN` 取得最低 MAE = `1.6590`**（最低偏差 `+0.1461`），优于 `M0a-Persistence`（`1.6906`）、`M2-MaskedGRU`（`1.7270`）、`M1+K1`（`1.7328`，配对空间块 Bootstrap `ΔMAE = +0.0737 [+0.0509, +0.0957]`）与 `M1-Base`（`1.8668`）；`M3+M1-Hybrid` 取得最低统一 `PCI` **RMSE = `2.6636`**（$R^2 = 0.5436$）以及 **`Full-5` 合成 `PQI` 最低 MAE = `0.6527`**（同时领先 `RQI` `0.4785`、`SRI` `2.6101`）；外侧缺项车道 `PCI-Fallback`（`n = 2,780`）上 **`M3-KG-STMTN` 取得最低 MAE = `2.4801`**（相对 `M1+K1` 降低 `+0.2396 [+0.1912, +0.2859]`）。
- **知识消融、校准与跨路边界**：`K1`（统一 `PCI` `+0.1340`、`PCI-Fallback` `+0.3890`）、`K4`（统一 `PCI` `+0.0218`、`PCI-Fallback` `+0.0403`）与 `K3`（统一 `PCI` `+0.0250`、`PCI-Fallback` `+0.1136`，并将自然演变 `>2` 分反物理跳升率压至最低 **`2.46%`**）在盲测集均呈正向显著增益；80% 共形校准使 `M1+K1` 经验覆盖率达 `80.67%`、`M3+M1-Hybrid` 取得主模型最佳 Winkler 分数 `8.2415`；7 路 LORO 中 `M1+K1` 仍显著优于 `M1-Base`（`+0.0653 [+0.0359, +0.0948]`）并在老旧退化路线（云罗 `G2518`/`S51`）优于持续性，但受新开通满分平坦路线影响，全网微平均由 `M0a-Persistence` 领先（`1.6906` vs `1.9377`）。
- **测试与基线保护**：83 项预测与基线测试全部通过（`-W error::FutureWarning`），全部 6 份受保护冻结清单及 `Pred-S3` 清单（42 输入 / 27 输出）均 `drift=[]`。最终批次 **`Pred-S4`（可追溯预测推理服务封装、前瞻性适用规则预览与论文实验整理交付）** 待用户授权启动。

## 2026-12-07 性能预测层 Pred-S4 完成（预测层全阶段收官）

获授权完成路面性能预测层最终阶段 **`Pred-S4`**，在不触碰任何既有受保护封存文件的前提下实现只读可追溯预测服务、前瞻规范适用性规则预筛、Demo 前端「性能预测」工作区及硕士论文实验章节总装包，并通过 `review-astra` 跨模型只读审查八项强化后完整重打包与验收（[thesis_prediction_chapter_pack.md](archive/legacy_results/research/performance_prediction/pred_s4_delivery/thesis_prediction_chapter_pack.md) · [api_documentation.md](docs/api_documentation.md)）：

- **跨期隔离推理制品与 2025 运营快照**：打包 `runtime_models_2023.pkl`（截至 2023 年结果拟合）与 `runtime_models_2024.pkl`（截至 2024 年结果拟合），4 个模型在验证窗与锁定测试窗各 11,706 条逐行回放的最大绝对误差分别仅为 `4.77e-6` 与 `6.68e-6`；构建 `2025` 运营前瞻快照（`14,744` 个单元：`Full-5` `8,925`、`PCI-Fallback` `5,819`，`K2` 违规为 `0`）、2023 缺次年检测补齐快照（`36` 个单元）及 `2020–2025` 实测轨迹表（`68,270` 条，热查询 `P95 < 5 ms`）。
- **统一 API、前瞻规则联动与 Demo 交互**：通过 [api.py](archive/legacy_src/pavement_knowledge/prediction/api.py) 的 `create_unified_app` 扩展 `GET /api/v1/prediction_catalog`、`POST /api/v1/predict_performance` 与经哈希校验的 `/prediction/figures/{name}`，并在 [index.html](archive/legacy_app/index.html) / [prediction_view.js](archive/legacy_app/prediction_view.js) 交付「性能预测」工作区（支持 `2023/2024/2025` 基准年切换、`Full-5` 与 `PCI-Fallback` 自动/强制降级、情景指标覆盖重算、80% 共形区间 SVG 轨迹图、已审核规范规则前瞻预筛与一键回溯原始 Excel 检测证据）；所有预测与规则预筛均严格标记 `knowledge_kind = "model_prediction"`。
- **测试与全清单零漂移验收**：**136 项** 预测、知识 API 与基线保护测试全部通过（`-W error::FutureWarning`），全部 7 份既有封存清单与 `pred_s4_delivery/manifest.json`（242 输入 / 14 输出）均 `drift=[]`，`pavement_knowledge.duckdb` 与 `uv.lock` 字节未变。授权的 `Pred-S0`—`Pred-S4` 性能预测层全部收官。

## 2026-12-11 路网级五年衰减预测扩展（方法二：协变量驱动非齐次马尔可夫链）

在不触碰任何既有预测代码、数据库及 8 份封存清单的前提下，新增并验证面向五年养护规划的**协变量驱动非齐次马尔可夫链**（[markov_5yr_v1.yaml](archive/legacy_configs/prediction/markov_5yr_v1.yaml) · [markov_chain.py](archive/legacy_src/pavement_knowledge/prediction/models/markov_chain.py) · [run_markov_five_year.py](archive/legacy_scripts/prediction/run_markov_five_year.py) · [test_markov_five_year.py](archive/legacy_tests/prediction/test_markov_five_year.py)），并通过 `review-astra` 跨模型只读审查八项强化后完整重跑：

- **三组实验与短长衔接**：① 时间滚动外推（`A1` 1–4 年 / `A2` 1–3 年 / `A3` 1–2 年，拟合按起报年截断养护证据）中，`A3` 引入 `Tobit` 删失高斯混合锚定（保留 `PCI=100` 点质量 `S0`）使 `PQI` 与 `SRI` 第 2 年 RPS 降至 `0.0507` 与 `0.0997`；② 七路留一 5 年盲测（`6` 路 `h=5` `4,568` 条 PCI / `4,388` 条 PQI·SRI + `S6` `h=4` `3,038` 条）中，**`MC-3-CalibratedGBDT` 取得最低 5 年 `PCI` RPS = `0.0831`（MAE `2.9539`）与最低 `PQI` RPS = `0.0726`（MAE `1.0516`）**，显著优于 `MC-0`（`0.1325 / 0.0957`）与线性外推 `MC-2`（`0.1911 / 0.1368`）；③ `2026–2030` 全网规划推演（`14,744` 单元）输出 0%/3%/5% 重车增长情景下路网等级与预警里程（3% 情景 2030 年 `MC-2`/`MC-3` PCI 预警里程 `392.2 / 357.7` 车道公里）及 4 幅 600 DPI 图件，全部标记 `knowledge_kind = "model_prediction"`。
- **验收**：`test_markov_five_year.py` 等 6 个预测与基线保存测试文件共 **113 项**全部通过（`-W error::FutureWarning`），全部 8 份受保护封存清单均为 `drift=[]`（[markov_5yr_report.md](archive/legacy_results/research/performance_prediction/markov_5yr_planning/markov_5yr_report.md) · [manifest.json](archive/legacy_results/research/performance_prediction/markov_5yr_planning/manifest.json)）。

## 2026-12-12 第 1 批整改（F0 只读审计与结论校准完成）

完成零漂移 F0 事后只读审计（[f0_audit_report.md](archive/legacy_results/research/design_audit_f0/f0_audit_report.md) · [summary.json](archive/legacy_results/research/design_audit_f0/summary.json) · [manifest_guard.py](archive/legacy_src/pavement_knowledge/audits/manifest_guard.py)）：确认广云 G80 2020/2025 原表存在 `654` 个非满分同值及 `640` 个病害向量完全相同单元（剔除后 `M3` 与 `Persistence` 的 MAE 排名反转）；一年 `M3 vs Persistence` `ΔMAE` 在 1/5/10 km 块尺度的 CI 均跨零（`ΔRMSE` 显著）；五年实验 B 补算 `Persistence` 后其微平均 PCI RPS（`0.0678`）优于 `MC-3`（`0.0831`），但 `PQI/SRI` 与 PCI 路线宏平均仍由 `MC-3` 占优；五年队列 `PCI < 90` 留存率仅 `13.32%`（IPCW 后预警率升至 `9.97%` / 截断 `8.64%`）；`Hybrid` 降级车道点预测预警仅命中 `1/452`、`Full-5` 联合覆盖率为 `42.22%`。13 项专项与基线测试通过，9 份保护清单全部 `drift=[]`。

## 2026-12-12 第 2 批整改（知识层 `knowledge_v3` 核心修复完成）

在不改动任何冻结文件的前提下构建隔离包 [knowledge_v3](archive/legacy_src/pavement_knowledge/knowledge_v3/)，并经 `review-astra` 审查修复全部 9 项 P1 缺陷：① `normative_snapshot_v3` 从 8 份规范构建 `3,128` 条款 / `4,048` 分块 / `3,128` 图节点（共享 ID 内容 SHA-256 100% 一致）；② `active_rules_v3.json` 统一编译 `21` 条既有规则与 `5` 条已签核 WP1 规则（含适用域与跨阶段消歧），静态关系分离 `HAS_DIFFERENT_THRESHOLD` 与查询期 `CONFLICTS_WITH`；③ 修复 `TemporalContext` 年度截断与检测行内未来养护回填泄漏、保留多段车道与原表区间/方向冲突提示、接入 `OfflineEvaluatorV3` 与四层指标数值绑定引用拦截。`94` 项测试通过（`-W error::FutureWarning`），9 份保护清单全部 `drift=[]`。

## 2026-12-12 第 3 批整改（Batch 3A 知识层消融与 Batch 3B 预测层 v2 完成）

- **Batch 3A（知识层独立验证）**：构建 `21` 题零暴露基准 [knowledge_v3_unexposed](archive/legacy_data/benchmark/knowledge_v3_unexposed/)（与既有路段/1km 块/来源重叠度全部为 0）与空白双工程师盲审模板；G0→G3 零暴露必需证据组召回率由 `47.92%` 升至 `82.29%`、完整通过率由 `0%` 升至 `75.00%`；纯增量对比证实 6,000 字符上限导致 `-7` 组净负增益（丢失 16 组），D1 案例漏斗实证 `1,730` 条 B 级/`0` 条 A 级案例在严格时间截止下的稀缺性（P13 可用 `7/50`、留出可排序 `0/6`）。
- **Batch 3B（预测层 [prediction_v2](archive/legacy_src/pavement_knowledge/prediction_v2/) 与复审整改）**：按实测上行 `A/C/E`、下行 `B/D/F` 拓扑重建 `68,270` 年度观测与 `53,490` 跃迁（逐行对齐 v1）；经 `review-astra` 审查修复跨校准分区邻居泄漏（重合 `0`）、`pci_fallback` 禁用 PQI 风险（`unavailable_pci_only`）、混合结构单元不参与聚合（`6,946` 条）、P6 子案例最晚后测年截断、MPS/CPU 四组分层探针（最大差 `2.86e-06`）与面板脚本不覆盖运营文件等 6 项问题。`TwoStage+K1+K2abcd` 降低 RMSE（`2.6966` vs 持续性 `3.1543`）但 MAE（`1.7132` vs `1.6906`）与 LORO 仍未超过持续性；`Full-5` 联合共形覆盖率达 `85.23%`（低 PCI 子集 `81.63%`），`pci_fallback` 预警命中 `28/452`。`121` 项测试通过（`-W error::FutureWarning`），9 份保护清单 `drift=[]`。

## 2026-12-12 第 4 批整改（Batch 4 Markov v2、区间规范预筛与统一 API/UI v2 完成）

- **Markov v2 与双路径五年规划（[markov_v2.py](archive/legacy_src/pavement_knowledge/prediction_v2/markov_v2.py)、[markov_5yr_v2_report.md](archive/legacy_results/research/markov_5yr_v2/markov_5yr_v2_report.md)）**：强制全表纳入 `Persistence` 基线、并列 unweighted 与 `IPCW / IPCW-p99` 留存口径；`InflatedOrdinalAnchor` 将 2024 `full_5` 首年实测 TVD 由高斯 `0.4620` 降至 `0.0418`（MAE `2.2229 -> 1.2894`）；五年空间回顾中微平均 PCI 预警高估由 `MC-3` `9.85%` 降至 `SoftConstrainedMarkov` `5.72%`，但严格因果截断（`2021→2025`）仍显示 1 年训练数据下第 4 年预警率 `13.27%` vs 实测 `6.57%`，`Persistence` 仍占优势；`Full-5` 64 条轨迹合成 JTG 5210—2018 PQI，`pci_fallback` 仅输出风险界（2026–2030 共 `1,179,520` 条）。
- **区间感知规则预筛与 Service/API/UI v2**：[interval_rules.py](archive/legacy_src/pavement_knowledge/prediction_v2/interval_rules.py)（4 层 `TypedRuleInput`、26 条已审核规则 5 态判定与独立 `recommendation_status`）、[service_v2.py](archive/legacy_src/pavement_knowledge/prediction_v2/service_v2.py)（修复 `model_age_years`、分页上限标 `not_evaluated`、分离 `raw_p10/p90` 与 `conformal_lo/hi`、过滤零权重 K2、`cutoff_maintenance_flag` 支持域、DuckDB 只读离线运行）、[api_v2.py](archive/legacy_src/pavement_knowledge/prediction_v2/api_v2.py)（`create_v2_unified_app` 保留 v1 路由并挂载 `/api/v2/*` 与缺失制品 503 处理）及非破坏性增量面板 [prediction_v2_panel.js](archive/legacy_app/prediction_v2_panel.js)（通过 `app/prediction_view.js` 挂载，`app/index.html` 保持未改）。
- **验收与遗留人工项**：经 `review-astra` 审查修复全部 5 P1 + 4 P2 缺陷后，v2/audit/baseline `147 passed` + 隔离 Qdrant 索引副本下 `tests/prediction` `152 passed`（合计 `299 passed, 0 failed`，宿主机原有 PID `19999` 持有 `databases/p7_index/qdrant/.lock` 未改动），9 份保护清单 `drift=[]`。仅剩两项需人工完成：双工程师盲审填写 [human_blind_review](archive/legacy_data/benchmark/knowledge_v3_unexposed/human_blind_review/) 及广云 G80 2020/2025 原始 Excel 同值溯源。

## 2026-12-12 追加整改：双模型独立盲审与广云 G80 异常 2025 年段丢弃

- **双模型独立只读盲审（[dual_model_blind_review_report.md](archive/legacy_results/research/knowledge_v3/dual_model_blind_review/dual_model_blind_review_report.md)）**：`Antigravity Neon High` 与 `Codex GPT-6.3-Astra xhigh` 在白名单只读隔离下分别独立完成 21 题零暴露基准盲审并运行官方 `cohen_kappa_scorer.py`：`rating` 与 `evidence_rating` 均取得 `n=21, agreement_rate=1.0, cohen_kappa=null`（21/21 全部判 `1`，依协议期望一致率为 1 时 κ 未定义）。原始人类空白模板 [human_blind_review](archive/legacy_data/benchmark/knowledge_v3_unexposed/human_blind_review/) 保持零修改（`UNEXPOSED_DRIFT=[]`）；本结果明确界定为 Dual-LLM 独立盲审（不替代人类执业签审）。
- **广云 G80 非满分同值 2025 年观测丢弃与复审整改**：从 `panel_v2`、`operational_2025_v2`、P6 先验池（排除 17 个含异常后测的父案例）与 `markov_v2` 全流程丢弃广云 `654` 条 `PCI_2020 == PCI_2025 < 100` 的 `2025` 年观测，保留 `2020—2024` 有效历史；清洗后跃迁 `52,836`（`2024→2025` `11,052`）、运营快照 `14,090`、五年规划 `1,127,200` 条。经 `review-astra` 审查并修复 P1（在清洗后 v2 上重拟合 30 次 `MC-3`、`mc3_fit_support.csv` 确认剔除 635 条异常 PCI）与 P2（固定起点 `6,594` / `518` 将被丢弃终点视作删失，五年留存 `4,420/6,594 = 67.03%`、`36/518 = 6.95%`）。全量校验：`152`（v2/audit/baseline）+ `152`（隔离索引 `tests/prediction`）= **304 passed, 0 failed**（`-W error::FutureWarning`），9 份受保护清单 `drift=[]`。

## 2026-12-12 Agent 编排前置整改完成

后续工具使用 [统一决策服务入口](archive/legacy_src/pavement_knowledge/prediction_v2/decision_api.py)，以 `.venv/bin/python scripts/knowledge_service.py serve` 启动，确认 `/api/v2/health` 返回 `decision_contract=s1` 和 `status=ok`。原 v1 与旧 v2 工厂仅用于历史对照。独立预筛改为按单元和年份回读归档预测，详见 [接口文档](docs/api_documentation.md#agent-编排前置接口s1)。

五项联合区间已用于预测规则预筛。广云异常按 2025 年隔离，涉及 654 个单元、19 个子案例和 17 个父案例。严格历史模式无入档凭据时禁止预测。降级单元仅作 PCI 趋势参考，保留复测提示。14,090 个运营单元通过[全量核验](archive/legacy_results/research/decision_preconditions/verification.json)，317 个分组测试通过，9 份保护清单无漂移。未开始 Agent 编排，未调整模型。详见[进度及限制](docs/progress.md#2026-12-12-agent-编排前置整改验收)。

## 2026-12-12 路网养护决策 Agent 编排设计

[编排方案 v0.1](archive/legacy_docs/agent_orchestration.md) 按 JTG/T 5310—2026 设计日常养护与预防养护两条路径，分开管理工程需求、规划入库和年度入选。当前只完成方案和数据可用性核对，未实施决策系统。后续建议先做路网底册、S1 接入和检测时效校验。现有 2025 年末快照可供情景研究，不能代替最新检测和当地计价、资源及处治效果依据。

## 2026-12-12 LLM 自适应编排提案

[v0.2 设计](archive/legacy_docs/agent_adaptive_workflow.md)保留 v0.1 的规范程序和四个专业分工，提出按待决问题动态取证和比较替代方案。已核对云罗两类缺项模式。后续用确定性分组和固定取证顺序作对照，尚未实施或验证动态编排的增益。

## 2026-12-12 多规范编排方案

最新设计入口为 [v0.3 多规范编排方案](archive/legacy_docs/agent_multistandard_workflow.md)。按广东高速路段目标组织需求、分阶段取证、检查与日常任务、预防工程、分项费用和年度建议。JTG/T 5410—2026 表 4.3.3-1 高速公路 PCI 表注与表体的对应关系待专业确认。该方案未启用新规则，未实施编排或生成正式计划。

## 2026-12-12 LangGraph 与 Harness 设计

[v0.4 运行设计](archive/legacy_docs/agent_harness_design.md)沿用 v0.3 的业务依据。LangGraph 管理状态、分流、补证和复核，LangChain Core 连接模型与受控工具。文档目录内的[只读样例](archive/legacy_docs/agent_harness/verify_design.py)已用真实 S1 与模拟模型核对 10 个场景。没有接入真实模型、生产路由、持久化或写库。后续先解决现有环境与 uv.lock 中 LangGraph 等依赖不一致的问题，再开展 H0 运行基础、H1 底册与证据复核。[验收方案](archive/legacy_docs/agent_harness/acceptance.md)区分控制检查与待实施的业务、模型对照试验。

## 2026-12-12 H0 养护 Agent 运行基础完成

[H0 验收与复现](archive/legacy_docs/agent_h0.md) · [运行器](archive/legacy_src/pavement_knowledge/agent/runtime.py) · [执行记录](docs/progress.md#2026-12-12-h0-养护-agent-运行基础)。四份实验清单固定了根 `uv.lock`，Agent 使用 `uv sync --project environments/agent --python 3.12 --locked --extra prediction` 和 `environments/agent/.venv/bin/python`。基础环境可省略预测依赖。已验证受控只读动作、越权拦截、复核过期、跨进程恢复、并发重放与 S1 健康状态。68 项 H0 测试与 162 项既有回归均通过，9 份保护清单零漂移。

当前仅支持可信宿主下的本地只读工具。回执保存前异常退出可能重读，确认缺项不放行工法。未连接实际 LLM、未上线业务审批。下一阶段 H1 为 A1 底册与 A2 证据复核、同类问题合并、待办和来源回查，尚未启动。

## 2026-12-12 H1 路网底册与证据复核完成

[H1 使用说明](archive/legacy_docs/agent_h1.md) · [本轮报告](archive/legacy_results/research/agent_h1/f8b202fe88d975c1b9989609/report.md) · [执行记录](docs/progress.md#2026-12-12-h1-只读取证与全网对账)。使用 `environments/agent/.venv/bin/python -B scripts/agent_h1.py`。本机运行 `f8b202fe88d975c1b9989609` 按 2025 年末运营快照对账 14,824 个主网格单元，逐行复核 14,090 个运营单元，隔离 654 个，水泥路面另列 80 个，8 个历史变体不重复计量。固定 82 组与归并 32 组展开后保留相同的 34,426 条对象与问题关联。32 张本机票据仍待人工复核，确认缺项不等于解除限制。

308 项测试通过，9 份实验保护清单零漂移。全网走确定性路径，受控模型使用测试替身。应评范围、精确检测与入档时间、分项覆盖、结构与历史冲突仍待核实。尚未启动 H2 的技术状况判定、病害诊断与养护需求分析。

## 2026-12-12 H2 技术状况、病害与养护需求

[H2 使用说明](archive/legacy_docs/agent_h2.md) · [本轮报告](archive/legacy_results/research/agent_h2/3589abc3c4096ac303594ea2/report.md) · [工程师复核](archive/legacy_results/research/agent_h2/3589abc3c4096ac303594ea2/review.csv) · [执行记录](docs/progress.md#2026-12-12-h2-路面技术状况与养护需求分析)。在 H1 版本 `f8b202fe88d975c1b9989609` 上运行 `environments/agent/.venv/bin/python -B scripts/agent_h2.py`，得到 `3589abc3c4096ac303594ea2`。14,090 个运营单元中 1,086 个有正值病害，147 个需要优先核对安全现况。388 个命中预防需求参考表，264 个兼有修复核查线索。实测与预测分列，5,456 个降级单元无预测工法结论。已核对 363 项测试，9 份保护清单零漂移。

53 组 H2 复核仍待人工处理，独立库为 `databases/agent/h2.sqlite3`。未知条件无自动放行。优先核实当前巡查记录、检测日期、分项覆盖、已批地方阈值、工程完工及结构证据，工程师复核需求、反例和设计表注。尚未运行真实 LLM 策略实验。未进入 H3 投资与排序或 H4 计划与展示。

## 2026-12-12 H3 养护投资与项目组合

[H3 说明及试算命令](archive/legacy_docs/agent_h3.md) · [全网报告](archive/legacy_results/research/agent_h3/2e799c11c7cdaab49317d590/report.md) · [复核单](archive/legacy_results/research/agent_h3/2e799c11c7cdaab49317d590/review.csv) · [执行记录](docs/progress.md#2026-12-12-h3-养护投资与项目组合)。H2 运行 `3589abc3c4096ac303594ea2` 经 `environments/agent/.venv/bin/python -B scripts/agent_h3.py build --h2-run 3589abc3c4096ac303594ea2` 得到 `2e799c11c7cdaab49317d590`。复跑编号一致。388 个单元级草案对应 1,269 个互斥工法备选。310 个单元能做普通路段的条件量价试算，724 条主体费用区间。207 个有三种同范围报价。78 个跨界或桥隧单元保留待核。参考价、实测、预测风险、规范算例和合成情景分列。

`databases/agent/h3.sqlite3` 中 47 组待审。签收不批准工法、工程量、预算或权重。正式项目名次、收益与年度可行性仍缺依据。联合 452 项测试通过，核验 9 份冻结清单 830 项零漂移。未改 H1/H2 票据和根锁文件，未启用真实外部 LLM。等待补证和后续阶段授权，尚未启动 H4 动态项目库、年度计划和可视化。

## 2026-12-12 H4 动态项目库与年度养护建议

[操作说明与规范](archive/legacy_docs/agent_h4.md) · [工作台](archive/legacy_results/research/agent_h4/9ade9a628cb8d594f43b4e3d/workbench.html) · [全网报告](archive/legacy_results/research/agent_h4/9ade9a628cb8d594f43b4e3d/report.md) · [待审材料](archive/legacy_results/research/agent_h4/9ade9a628cb8d594f43b4e3d/materials.csv) · [情景对照](archive/legacy_results/research/agent_h4_scenarios/9ade9a628cb8d594f43b4e3d/README.md) · [执行记录](docs/progress.md#2026-12-12-h4-动态项目库与年度养护建议)。H3 `2e799c11c7cdaab49317d590` 经 `environments/agent/.venv/bin/python -B scripts/agent_h4.py build --h3-run 2e799c11c7cdaab49317d590` 构建 H4 `9ade9a628cb8d594f43b4e3d`。情景日 2026-12-12，事实截止 2025-12-31，按下一完整年度编制 2027 建议、2027～2031 滚动草案。2031 无预测，须更新数据和政策依据。

7 路段、14,824 主网格。147 个安全线索单元优先复查，2,856 个日历窗口加 1,215 条维修复查，388 个预防候选，核验列入与确认暂缓均为 0，金额未知。28 组材料均待审，`databases/agent/h4.sqlite3` 保存复核进度，`databases/agent/h4_versions/` 仅有真实初版。隔离测试的调整、回执和五组假设试排不得视为批准计划。使用 `status/verify/history/inspect --run 9ade9a628cb8d594f43b4e3d` 复查，真实补证再经 `revise` 或 `roll` 更新。533 项联合测试通过，9 份保护清单 830 项零漂移。未签发、派工、报送或使用真实外部 LLM。

H0～H4 已完成本地研究实现。业务使用前需核实 2026 年批复和执行、最新外部评定、分项覆盖、地方阈值和技术签认，补同基期量价、可用资金及施工、交通、环保条件。仍需独立工程师复核与模型策略评价，未授权自动审批或生产部署。

## 2026-12-13 Agent 系统综合联调与智能性评价

[评价说明](archive/legacy_docs/agent_evaluation.md) · [结果报告](archive/legacy_results/research/agent_evaluation/20261212/report.md) · [运行记录](docs/progress.md#2026-12-13-agent-系统综合联调与智能性评价) · [冻结配置](archive/legacy_results/research/agent_evaluation/20261212/protocol.json)

H4 初版 `9ade9a628cb8d594f43b4e3d` 为本轮基准。两次完整临时重建通过，H1～H4 原库仍有 32、53、47、28 张待审票据。真实全网仍走确定性路径。已用 DeepSeek 做四个动作接口联调、24 道脱敏或合成调查题的组间对照、8 道合成开放题的两次回答。本轮授权上限 500 次，含连通性测试共用 453 次，已结束。后续复核执行 `environments/agent/.venv/bin/python -B scripts/agent_evaluation.py run`，从本机账本只读重放，再执行 `analyze` 与 `verify`。避免再次联网或将剩余调用量用于其他任务。原文和凭据不外发。

B3 自适应 28/48，B2 固定顺序模型 24/48，按来源聚类的差值区间跨零。B3 正确转办较多但对可交付情景更容易过度暂停。专用规则分支 24/24 只适用于这组可枚举开发条件。继续由程序控制准入、前置、资金和生效，模型用于有限补查建议与解释。计分和开放题核查均非独立工程师评审。582 项联合测试通过，保护清单 830 项零漂移，248 条轨迹和 496 份回执已离线重放。后续需独立标注与新留出组。真实工程资料不足事项沿用 H4，未授权生产审批、派工或报送。

## 2026-12-13 养护决策对话客户端

用户将目标明确为面向道路养护业务的通用对话助手。优先从[本机决策工作室](http://127.0.0.1:8771/)自由提出目标、在执行过程中核对证据、继续追问和改稿。H0～H4 保留为受控工具及冻结资料来源。启动方式、样例和边界见 [使用说明](archive/legacy_docs/maintenance_client.md) 及[联调进度](docs/progress.md#2026-12-13-本地养护决策对话工作室)。

前后端分别位于 `app/maintenance`、`src/pavement_knowledge/agent_client`。运行 `environments/agent/.venv/bin/python -B scripts/maintenance_client.py`，或在 macOS 使用 `scripts/start_maintenance_client.command`。客户端仅查登记研究草案和假设情景，不写回 H1～H4。用户仅授权本次客户端脱敏联调 20 次 DeepSeek 请求，交付时共计 12 次，后续以 `databases/agent_client/trial_20261213.sqlite3` 为准，禁止重置额度或复用前一轮评价授权。原表、精确位置、量价及原文仅本地查阅。暂不能把开发对话当作独立工程判断能力评价。

## 2026-12-13 通用养护 Agent 详细设计

[下一版架构](archive/legacy_docs/maintenance_agent_architecture.md)与[开源选型依据](archive/legacy_docs/agent_harness_reuse.md)已整理。建议由一个主 Agent 持续跟进用户目标，按需调用 A1～A4，按交付内容核验规范、证据与权限。先验证重启后能追问原表、换统计口径能重算，再逐步引入情景分支和补测回流。当前仅完成设计与合成组件验证，运行中的客户端、H0～H4、依赖和模型授权均未变更。

## 2026-12-13 对话客户端 C1～C6 实施设计

续接[技术方案总览](archive/legacy_docs/agent_client_plan/README.md)、[验收用例](archive/legacy_docs/agent_client_plan/acceptance.md)及[基线复核](archive/legacy_docs/agent_client_plan/baseline.md)。目前均为设计，尚未实施。C1 连续会话，C2 证据和主张，C3 自主编排，C4 情景回流，C5 专业协作，C6 独立评价。第一条拟验收路径是重启服务后还能追问原表第二行，改变排序后仍能回原行。现有校验器有比较关系写反仍放过的反例。既有 330 项选定回归通过，不能替代新版 54 条开发验收或新留出评测。旧远程额度不延用。

## 2026-12-13 客户端 C1

已完成[连续对话与恢复](archive/legacy_docs/agent_client_plan/delivery.md)，从 [工作室](http://127.0.0.1:8771/) 进入。使用独立 Agent Python，沿用登记 H4 和原模型账本。C1 增加会话库、精简 LangGraph 检查点、独立格式偏好、序号补读和显式取消，浏览器旧历史只读。用户追加授权按序实施 C2～C5，未启动 C6，既有模型联调额度已用完。

## 2026-12-13 客户端 C2

已实现[数字、比较与引用](archive/legacy_docs/agent_client_plan/delivery.md)。统计保留原始整数对、度量单位、成员摘要与缺测政策。结构化比较由本机核算，自由文本仍需复核。C1 的旧表可读，缺少新凭据时需重查。浏览器曾在等待下载事件时中断，复测确认已生成文件并发起保存请求，未检查系统下载目录。 下一项 C3 接入动态计划、工具目录与运行中补充要求。

## 2026-12-13 客户端 C3

已实现[目标驱动编排与执行中改口](archive/legacy_docs/agent_client_plan/delivery.md)。同脚本对照中，直接答复与双工具查询的新旧模型请求数分别同为 1 和 2。重复动作旧策略 2 次停止，新策略 3 次后受限交付，两者均只读一次。三批互异请求两者均使用 3 次提案，旧策略停在 2 份回执，新策略保留 3 份并提示本轮上限。以上为脚本测试，不能据此推断真实模型效果。 按追加授权进入 C4。

## 2026-12-13 客户端 C4

已实现[假设试排、分支与复核](archive/legacy_docs/agent_client_plan/delivery.md)。所有变化限新博两处控制样例，386 项未参加。只读 H4，保存不可变回执，按元核对到分。完整试排始终作为交付值，额外运行受影响组复算作一致性检查，没有启用直接跳过全量核验的优化。浏览器确认发起保存，文件内容由 HTTP 集成测试核验。 按追加授权进入 C5。

## 2026-12-13 客户端 C5

已实现[专业调查、项目库与年度讨论稿](archive/legacy_docs/agent_client_plan/delivery.md)。主 Agent 按目标使用 15 项基础工具和 14 项专业工具。专业调查以 H0 授权逐路段执行，每个子任务限一次本机读取，禁止递归委派或代签。资料预检和项目变更是独立的本机动作，研究副本不改变登记计划。当前脱敏联调额度已用 20 / 20，常用指令和工具在本地可用，陌生问题的模型编排只做过脚本验证。尚无独立专业盲审。 C6 未启动。若以后开展智能性评价，需独立留出任务、复核者和单独的模型调用授权。

交接从[本机养护工作室](http://127.0.0.1:8771/)、[使用指南](archive/legacy_docs/maintenance_client.md)、[逐项验收](archive/legacy_docs/agent_client_plan/delivery.md)、[年度讨论稿](archive/legacy_results/research/agent_client_upgrade/20261213/annual_2027/%E5%B9%B4%E5%BA%A6%E8%AE%A8%E8%AE%BA%E7%A8%BF.md)进入。C1～C5 合计 45 条开发用例，联合回归 695 项通过，含客户端 113 项。H4 登记版 `9ade9a628cb8d594f43b4e3d` 与旧模型账本未变，9 份保护清单 830 项完整。实际预算、量价、上年执行、签认和 2031 年预测不足，核验列入 0 项不表示无需养护。旧评价额度和客户端联调额度不得跨用途使用。

## 2026-12-13 客户端 C6 阶段一

已对登记版 `9ade9a628cb8d594f43b4e3d` 的 48 题、432 次既有记录完成[内部冻结评价](archive/legacy_results/research/agent_client_evaluation/20261213/report.md)、[离线审计](archive/legacy_results/research/agent_client_evaluation/20261213/audit.json)和[分项验收与回退演练](archive/legacy_docs/agent_client_plan/delivery.md#c6综合联调与独立评价)。从仓库根目录用独立 Agent Python 执行 `scripts/agent_client_evaluation.py report` 和 `audit`，命令和范围见[进度记录](docs/progress.md)。不重发请求，不复用历史额度。

R3 动态组 73/96，R2 固定组 82/96，差值 −9.38 个百分点，6 簇 95% 区间跨零。R3 受限事项 46/58 正确处理，校验后明确误放 0/58，维持原有确定性控制。五库共 1,418 次，4 次费用未知。核心及本次冻结清单无漂移。历史 C5 源码构建差异与 C5 交付包分列。C6-09 尚缺独立工程师意见，[题面](archive/legacy_results/research/agent_client_review/20261213/blind_tasks.csv)和[匿名答卷](archive/legacy_results/research/agent_client_review/20261213/blind_review.csv)保留空白人评栏，评阅使用独立副本。当前试题后续只作回归，扩大能力需要新留出与独立复核。

## 2026-12-13 C6 收尾与客户端后续验收

**冻结研究。** [C6](archive/legacy_results/research/agent_client_evaluation/20261213/report.md) 已完成 48 个两轮任务、432 次运行的内部分析、费用核对与封存。R3 73/96，R2 82/96，审计 `all_passed: true`，校验 561/561。保持原评分与权限边界。

**后续修订。** [阶段 2 至 2.3](docs/progress.md#2026-12-13-c6-冻结研究收尾与后续客户端优化)处理参数校验、重复取证、拦截后记忆和措辞误拦，支持直接回答通用养护问题。隔离端口 8772 已验收通用问答、同会话本地取证、越权拒绝和两种视口，服务已停止。

**内部评价。** [逐组验收](archive/legacy_docs/agent_client_plan/delivery.md#c6-后内部评价)按接触历史分别计分。V2 的 C6 回归 16/16，新题 6/12。V2.1 的 C6 回归 16/16，V 组回归 10/12，新题 4/6。V2.2 的 C6 回归 15/16，V、U 组回归 14/18，新题 4/6。三批均无结构校验错误，V2 新题 V06 仍有一次空记忆追问。V2.2 保留 18b 误报及未完成项。已接触题只用于回归。

**独立验证。** `independent_expert_review: "pending"`。[盲评目录](archive/legacy_results/research/agent_client_review/20261213/)已备好 48 份题面与 288 份匿名答卷，人工评分仍为空。独立道路工程专家盲评和分歧裁决尚未实施。

## 2026-12-13 Phase 1 · Knowledge v4

[阶段报告](archive/legacy_results/research/knowledge_v4/knowledge_v4_report.md)与[复现命令](docs/progress.md#2026-12-13-phase-1--knowledge-v4)。修复就地热再生结构强度误引，按同一修订金标回放 G0–G3。H2 全网 14,090 单元、6 种工法，388 个候选中 268 个有至少两种 L1 备选，尚无两种均完成 L2 核验的单元。保留 PSSI 代理与严格弯沉待核两种口径，五例补测为反事实。111 项测试通过，9 份保护清单无漂移。v4 仅作隔离研究，未替换线上规则或修改历史封存。

## 2026-12-13 Phase 2 · Prediction v3

[报告](archive/legacy_results/research/prediction_v3/pred_v3_report.md) · [命令与验收](docs/progress.md#2026-12-13-phase-2--prediction-v3) · [运行预测](archive/legacy_data/prediction_v3/operational_2025_v3.parquet)。历史起点锁定 γ=0.5、α⁻/α⁺=0.08/0.12。解封后 11,052 行探索比较中，K1+K2abcd 中位数 PCI MAE 1.41410，K1 为 1.38028，v2 为 1.58627。主模型五项联合覆盖 78.30%，降级 PCI 覆盖 70.96%，区间评分退化，保留研究用途。14,090 行回放和 83 项测试通过，9 份保护清单及 v2 面板摘要完整。未替换现有服务，未启动 Phase 3。

## 2026-12-13 Phase 2b · Prediction v3

[当前报告](archive/legacy_results/research/prediction_v3/pred_v3_report.md) · [命令与验收](docs/progress.md#2026-12-13-phase-2b--prediction-v3) · [运行预测](archive/legacy_data/prediction_v3/operational_2025_v3.parquet)。v3 当前文件已按 Phase 2b 重建。历史 16 选 1 锁定 ThreeState-K1+K2abcd、forward_nexcp_weighted、balanced、γ=0.7。2024→2025 探索性五项联合覆盖 84.54%，Full-5 边际 PCI 覆盖 87.33%，降级 PCI 覆盖 69.55%。原 136 条降级全宽区间已消除，但低于 90 的降级样本仅覆盖 10/274，联合 PCI 仍有 36 条全宽。14,090 行回放零误差，91 项测试通过，保护清单与 v2 面板无漂移。未替换线上服务，未启动 Phase 3。

## 2026-12-13 Phase 3 · Decision v2

[研究报告](archive/legacy_results/research/decision_v2/decision_v2_report.md) · [复现与验收](docs/progress.md#2026-12-13-phase-3--decision-v2) · [清单](archive/legacy_results/research/decision_v2/manifest.json)。388 个候选完成 SMAA-2，310 个单元进入区间费用组合优化，78 个保留专项核查。稳健风险覆盖在 500 万元网格拐点选中 173 个单元，覆盖 34,996.62 风险加权平方米。20 组 Bel 门槛均未改变风险最优值。结果只表示参考预算下的暴露覆盖。67 项测试通过，9 份保护清单及 H3、v3 清单完整。未启动 Phase 4。

## 2026-12-13 Phase 4 · Agent v3

[阶段报告](archive/legacy_results/research/agent_v3/agent_v3_report.md) · [复现与验收](docs/progress.md#2026-12-13-phase-4--agent-v3) · [盲评规程](archive/legacy_results/research/agent_v3/human_blind_review/expert_review_protocol.md)。只读接通知识、预测、决策与 Workspace，未改线上服务。253 轮离线回放中历史记录、现行 V2.2 复算、V3 分别拦截 122、102、5 轮。91 轮无交付提案，仅有提案的 162 轮复算为 53 对 5。272 份回执精确重建，16 份按日志回退。历史拦截后放行的 117 轮通过程序复核，尚未独立人评。V3 内部压力样例拦截 24/24、误拦 0/12，八个场景通过。联合回归 396 项通过，9 份保护清单及预测、决策清单完整。两份 45 题空白评阅表已备妥，状态为 `awaiting_independent_human_engineers`。下一步交付 Phase 1–4 论文总结与盲评包，密钥单独保管。

## 2026-12-14 Phase A · Knowledge v4.1

[研究报告](results/research/knowledge_v4_1/knowledge_v4_1_report.md) · [复现与验收](docs/progress.md#2026-12-14-phase-a--knowledge-v41) · [清单](results/research/knowledge_v4_1/manifest.json)。Agent 独立环境运行 `scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py`。37 条规则与配套引用共 127 处逐字核验通过。区分硬底线、预处治前提和建议窗。就地热再生缺 PSSI、厚度、再生深度或病害范围任一核心观测时不计作 L2 已核验。两跳图打包在 6,000 字符预算下交付 56/61 个必需组，历史 96 题的 D−E 从 −7 改善到 +4。新增路线、等级、路面、工法映射和检测价格已通过合成网络验证。真实外部路网、工程师复核及实测补测成本仍待补充。

## 2026-12-14 Phase B · 年度概率预测 v3.1 与五年删失敏感性 v2.1

[研究报告](results/research/prediction_v3_1/pred_v3_1_report.md) · [复现与验收](docs/progress.md#2026-12-14-phase-b--年度概率预测-v31-与五年删失敏感性-v21) · [冻结配置](results/research/prediction_v3_1/selection_lock.json) · [清单](results/research/prediction_v3_1/manifest.json)。截至 2024 年的 41,784 条历史跃迁用于拟合与前推校准。11,052 条 2024→2025 观测仅作已解封后的探索性回放。评分后修订 ACI 历史反馈权重，总体 PCI 覆盖 82.5823%→82.4376%，仍高于原方案 82% 上界。五项联合框中 PCI 均宽缩减 59.09%，五项均宽未同步缩短。14,090 条运营预测和四情景、五年的 281,800 行删失敏感性包络单独保存。历史验收为专项 44 项、联合回归 243 项通过，26 份产物重建一致。未替换线上预测。

## 2026-12-14 Phase C · Decision v3

[研究报告](results/research/decision_v3/decision_v3_report.md) · [复现与验收](docs/progress.md#2026-12-14-phase-c--decision-v3) · [预算工作簿](results/research/decision_v3/ledgers/06_budget_route_summary.xlsx)。29 份产物与清单经两个独立进程各重建两次，逐字节一致。9 份核心清单、5 个锁定前端及 Phase A/B 无漂移。54 项专项和 386 项联合回归通过。全仓 1,497 通过、4 项开工前已有失败、0 个 FutureWarning。失败涉及 MPS 设备不可用、P11 旧路径、P0/P4 旧资料清单。历史断言和保护基线均保留，详见进度记录。未替换线上决策版本，未启动后续阶段。

## 2026-12-14 Phase D · 只读养护研究台

[验收报告](results/research/ui_audit_v3/ui_audit_v3_report.md) · [复核记录](docs/progress.md#2026-12-14--phase-d-只读养护研究台) · [清单](results/research/ui_audit_v3/manifest.json)。隔离入口为 8780 端口，受控读取 Phase A–C 数据。工法证据、年度预测、五年轨迹、排序、连片解与六张台账均可核对。核验原路网和三条陌生合成路线，55 组对比度通过。历史验收为 28 项专项、414 项联合回归通过。原生浏览器、读屏器及真实外部路网数据待复核。

## 2026-12-14 Phase E · Thesis evaluation v3

[论文报告](results/research/thesis_evaluation_v3/thesis_evaluation_v3_report.md) · [命令与验收](docs/progress.md#2026-12-14-phase-e--thesis-evaluation-v3) · [四层迁移](results/research/thesis_evaluation_v3/generalizability_master_audit.json) · [盲评规程](results/research/thesis_evaluation_v3/blind_pack/expert_blind_review_protocol.md)。本阶段只读复算封存的工程和研究产物，记录每项估计的方法、来源与适用范围。配对置换 10,000 次，公里块重抽 2,000 次，另枚举 128 种整路符号组合。72 份等支出解按工法、优先承诺、变动费及进场费核对。独立评审尚未开展，评分脚本仅在临时目录内用虚构工作簿与虚构映射测试。线上服务与 A–D 交付保持原状。

Phase E 专项 26 项、A–E 联合回归 226 项全部通过，均无警告。两个独立进程各自产出 26 份交付文件及[清单](results/research/thesis_evaluation_v3/manifest.json)，逐字节一致。9 份 F0 核心清单、未暴露集和 A–E 清单均为零漂移。两种格式的专家输入栏各 916 格均为空白。后续须由两位高工独立评阅，并用真实外部路网和新年度资料复验。

## 2026-12-14 prediction_v3_2 · 自然衰减、养护恢复与检测误差分离及 Agent V4 隔离接入

[阶段报告](results/research/prediction_v3_2/pred_v3_2_report.md) · [复现清单](results/research/prediction_v3_2/manifest.json) · [8 案例验收表](results/research/prediction_v3_2/v4_acceptance/acceptance_summary.csv) · [执行记录](docs/progress.md#2026-12-14-prediction_v3_2-潜态预测与-agent-v4-隔离接入)。独立目录 `src/pavement_knowledge/prediction_v3_2/`、`configs/prediction_v3_2/`、`data/prediction_v3_2/`、`results/research/prediction_v3_2/`、`tests/prediction_v3_2/` 产出 53 份研究产物与 281,800 行运营预测；广云案例基年实测 88.96、滤波初值 88.55 降至 2030 年 85.37，2027 年指定 Novachip 因 0 严格跨年工程不虚构恢复率并回退自然路径，云罗 K316+300 保留 `suspected_routine_patch`（8.27 m / 8.34 m）。经 `codex_review` 全部 4 P1 + 15 P2 整改后，离线 8 案例 8/8 通过、`tests/prediction_v3_2` 30 项通过、联合回归 163 项通过（`-W error::FutureWarning`）、桌面端 `1440×900` 与移动端 `390×844` 实测零溢出，全程 0 次外部 LLM 调用，9 份核心清单与未暴露基准零漂移；当前仅作科研预览，不替换线上模型。

## 2026-12-15 论文主线解耦与历史归档

经项目负责人授权，旧 F0 九份清单解除原地路径限制，历史摘要仍全量校验。25 个旧包、旧入口及配套文件共 233 个移动项，2,982 个文件，1,407,745,199 字节。全部移动项已按文件名、字节、修改时间、inode 和 SHA-256 复核。迁移前后目录、原件定位与隔离恢复方法见[归档清单](archive/ARCHIVE_MANIFEST.md)。对照实验与完整性校验需要保留本地归档。

共享代码集中于 [core](src/pavement_knowledge/core/)。H1/H2 与规范条款改读[运行输入](data/operational_inputs/README.md)，保留五个预测 v2 共享文件和规则继承所需的 v4 规则。Phase A 历史消融按 117 道已登记题的候选重算，与原 351 行逐字节一致。冻结模型通过精确类名映射加载，14,090 个单元的 PCI 中位数与区间上下限最大绝对差均为 0。Agent V4 的 B0/B1 仅在显式请求时从隔离子进程执行。

[最终验证原始输出](archive/VERIFICATION.md)记录 381 项联合测试通过、静态旧包导入 0 项、五个 HTTP 端点均为 200。Phase E、上游发布、诊断、Agent V4、F0 和未暴露题集均无漂移。两份模型账本和盲评母版保持原状。外部模型调用 0 次。未重训模型，也未以新版清单覆盖原发布。见[进度记录](docs/progress.md#2026-12-15-论文主线解耦与历史归档)。

## 2026-12-15 归档复审整改

完成 [九项复审整改](archive/VERIFICATION.md#九项复审整改)。A–D 与独立 PCI 回放用独立空目录，Agent V4 报告重建用已复制的评测目录，均须显式传入 `--out`。本地工作台强制核验 H1/H2，保留 147 个安全复核标记。历史 6 份校验表共 751 项，当前清单 165 个文件，原发布摘要及 58 份 [pre_slim 副本](archive/ARCHIVE_MANIFEST.md#迁移前版本副本)均通过。主线配置只保留项目定位与环境、LLM 设置，旧筛查参数按需加载。定向 36 项、七包联合 400 项通过，五个接口均 200，外部模型调用 0 次。完整命令见[进度记录](docs/progress.md#2026-12-15-归档复审整改与回归)。
