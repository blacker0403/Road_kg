# 项目接续

2026-12-05 已完成知识层三阶段检索与图谱升级，在保护既有 P8/P10/P14/P16 冻结基线的前提下新增 v2 检索与推理链路：

1. **解析与分块 v2（`databases/p7_index_v2`）**：修复 [standards_parser.py](src/pavement_knowledge/knowledge_extraction/standards_parser.py) 公式 `$$` 边界吞并缺陷（`JTG 5220-2020` 从 560 条恢复至 908 条完整单元），实现结构感知父子与表格行组重复表头分块（[chunking.py](src/pavement_knowledge/retrieval/chunking.py)）、本体领域词典分词 BM25 与常驻 Apple Silicon MPS `bge-m3` + `bge-reranker-v2-m3` 编码重排服务（[model_worker.py](src/pavement_knowledge/retrieval/model_worker.py)）。
2. **LangChain / LangGraph + DeepSeek 编排**：接入 `.env` 中的 DeepSeek API（`deepseek-v4-flash`，强制关闭 LangSmith 上报），封装五大确定性知识通道为 LangChain Retriever/Runnable（[langchain_retrievers.py](src/pavement_knowledge/retrieval/langchain_retrievers.py)），通过 4 节点 LangGraph（[langchain_orchestrator.py](src/pavement_knowledge/retrieval/langchain_orchestrator.py)）提供 `/api/v1/rag_query` 与 `retrieval_strategy="langchain"`，默认执行 `normative_synthesis` 隐私隔离与后置 `[E#]` 引用校验。
3. **离线关系抽取与规范图谱快照 `normative_43df5514ef262a276bc6a38e`**：对核心 4 本规范（`JTG 5142-2019`、`JTG/T 5142-01-2021`、`JTG 5421-2018`、`JTG 5210-2018`）的 451 条实质条款完成 DeepSeek 离线候选抽取，经原文逐字校验生成 445 条 `pending_review` 候选关系，已并入新版规范图谱快照并发布至本地 Neo4j `road-standards`（3,036 节点、5,182 边、2,468 条结构感知向量）。待人工复核表位于 [unified_edge_review.csv](results/standard_graph/unified_edge_review.csv)，可通过 [review_clause_edges.py](scripts/build/review_clause_edges.py) 回填至 `ontology/clause_edge_reviews.jsonl` 启用图谱扩展推理。

四类知识贡献实验另有[测试用例审核包 v0.2](data/benchmark/four_modules_v2/README.md)。本地 96 道正式题、20 道开发题和 74 对案例种子已完成 Codex 单次审核，含题源指纹、原表/条文定位、分组和逐项判分；主比较所用 32 道 T6 属 21 个连通组。方法开发取开发分册，评审材料留在评审侧。实验状态及核验命令见 [进度记录](docs/progress.md)。

## 2026-12-06 四类知识贡献测评完成

完成正式96题×A—G七组的672个运行单元、54份精简配置答卷、12个受控输入及其辅助评分、案例补池、分组统计与报告。结果位于 [测评报告](results/research/four_module_evaluation/测评报告.md) 与 [正式逐题评审册](results/research/four_module_evaluation/正式集逐题评审结果.md)。用户已授权DeepSeek处理去标识题目与必要证据片段，原始文件未上传。答题与辅助评审同用DeepSeek，不等同于独立工程师审核。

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

首轮超时后通过 `.venv/bin/python -m scripts.experiments.evaluate_four_modules_stage2 --mode live --workers 8` 续跑补齐 64 条留出评审。67 项测试通过，隔离审计 `frozen_drift: []`，Stage 2 封存及评估代码清单均完整。Gate 1 离线检查已接触留出题，显式表号定位在实时答题前封存。DeepSeek 同时作答和辅助评审。剩余人工工作为具名条款边及规则复核、历史盲评材料双审及本轮答卷的独立评分。[补强验收报告](results/research/four_module_evaluation_v2/v2_补强验收报告.md) · [命令、指标与验收记录](docs/progress.md)

## 2026-12-07 项目负责人批量签核

`project_owner_hut` 批量批准 42 条条款边及 5 条候选规则。条款边已纳入审核后邻接表，5 条规则登记于独立增补规则集。Stage 2 封存指标保留为本次签核前的历史结果。`human_double_review_sheet.csv` 的评分栏保持空白，待两位评审独立盲评。[条款边签核凭据](ontology/clause_edge_reviews.jsonl) · [已批准增补规则](ontology/rules/verified_standard_rules_v2_approved.yaml) · [验证记录](docs/progress.md#2026-12-07-项目负责人批量签核)

## 2026-12-07 性能预测层 Pred-S0 与 Pred-S1 完成

知识层 v2 归档于提交 `438d7a5` 后，修订 [AGENTS.md](AGENTS.md) 启动路面性能预测层第一批次（`Pred-S0` + `Pred-S1`），并通过 `review-astra` 跨模型只读审查与复跑核验：

- **Pred-S0 零泄漏双模态面板（`data/prediction/asphalt_panel_v1.parquet`）**：基于标准百米网格与 `>=80%` 覆盖率构建 **53,490 条** 沥青跨年过渡（`train` `30,078`、`val` `11,706`、封存 `test` `11,706`），重复来源配对及 23 项泄漏/溯源错误均为 `0`；严格分离车道确认养护、方向级未知车道候选与年份冲突，保留交通异常标记与全历史来源指针。
- **Pred-S1 验证集（`2023→2024`）评测**：`test`（`2024→2025`）行组保持物理隔离未读（`frozen_test_touched: false`），归档 6 模型共 `70,236` 条逐行预测（[pred_s1_report.md](results/research/performance_prediction/pred_s1_validation/pred_s1_report.md)）。统一 `PCI_standard` 上 `M1+K1`（CatBoost + 多源本体对齐知识）MAE 达 **`1.5530`**（自然演变组 **`1.4077`**，$R^2=0.4911$），相对 `M0a-Persistence`（`1.7619`）与 `M1-Base`（`1.6864`）显著下降（`M1+K1` vs `M1-Base` 的 1 km 空间块 Bootstrap `ΔMAE = +0.1335`，95% CI `[+0.0986, +0.1689]`）；`Full-5` 合成 `PQI` MAE 由 `0.8413` 降至 **`0.6585`**，外侧车道 `PCI-Fallback` MAE 由 `2.7386` 降至 **`2.114`**。平铺 `K2` 在 `Full-5` 主车道改善 `PCI/RQI/SRI`（`1.3627 / 0.5246 / 2.4497`），但在外侧降级车道略增方差（统一 `PCI` 相对 `M1+K1` 的 `ΔMAE` CI 跨零）。
- **测试与基线保护**：29 项预测与基线测试通过（`-W error::FutureWarning`），`freeze.json`（135）、`stage2_manifest.json`（25）、`assessment_code_manifest.json`（12）均为 `drift=[]`。下一阶段 **`Pred-S2`（MPS 时空多任务深度网络 `KG-STMTN` + `K3/K4` 规范物理约束）** 待用户授权启动。

## 2026-12-07 性能预测层 Pred-S2 完成

基于 `.venv` 内 `PyTorch 2.15.0`（Apple Silicon `mps:0` 确定性训练）完成 `M2-MaskedGRU`、`M3` 系列（`M3-NoK3-NoK4`、`M3-NoK3`、`M3-KG-STMTN`）及 `M3+M1-Hybrid` 在 `2023→2024` 验证集上的对照与 `K3/K4` 消融，并通过 `review-astra` 跨模型只读审查修复（[pred_s2_report.md](results/research/performance_prediction/pred_s2_neural/pred_s2_report.md)）：

- **严格因果与字节级封存**：内层空间块选轮重算 `K2` 先验（跨折引用 `0`），`K3` 软单调掩码仅读 $\le t$ 可见养护标志（零 `eval_only_*` 依赖），`Hybrid` 在 `2022→2023` 上用互斥的 `227 / 227` 个空间块分别拟合权重与校准共形区间；封存 `2024→2025` 测试集仅校验 Parquet 页脚、压缩数据页读取字节数为 `0`（`frozen_test_touched: false`）。
- **核心验证与消融结论**：`K4` 掩码双模态共享表征显著降低外侧缺项车道 `PCI-Fallback` 误差（`2.8042 → 2.4106`，`ΔMAE = +0.3936`，95% CI `[+0.2836, +0.5116]`）与统一 `PCI` 误差（`1.7446 → 1.6730`），并将共形覆盖率恢复至 `80.06%`；`K3` 规范耦合与软单调约束显著改善 `Full-5` 合成 `PQI`（`0.7872 → 0.7611`，`ΔMAE = +0.0261`，95% CI `[+0.0154, +0.0359]`），并将自然演变组统一 `PCI >2` 分反物理跳升率从 `6.25%` 压降至 **`2.73%`**（但点预测统一 `PCI` MAE 略增 `0.0475`）。整体点预测精度仍以树模型 `M1+K1` 最优（统一 `PCI` `1.5530`、`Full-5 PQI` `0.6585`、`PCI-Fallback` `2.1145`），`M3+M1-Hybrid` 在 `Full-5 RQI/SRI/PBI` 与物理一致性上形成互补。
- **测试与基线保护**：48 项预测与基线测试全部通过（`-W error::FutureWarning`），三份冻结清单及 `Pred-S1` 产物全部 `drift=[]`。下一阶段 **`Pred-S3`（授权解封 `2024→2025` 测试集开展锁定比较、滚动验证、7 路段跨路 LORO 与论文图表产出）** 待用户授权启动。

## 2026-12-07 性能预测层 Pred-S3 完成

获授权解封 `2024→2025` 冻结测试集（`11,706` 条跃迁、`452` 个 1 km 空间块），在不做任何测试反馈调参的前提下完成 11 模型一次性锁定盲测、3 个滚动起点、7 路段留一跨路泛化（LORO）、共形区间校准、子组/特征归因诊断及 5 幅 600 DPI 论文图表（PNG/PDF/SVG）导出，并通过 `review-astra` 跨模型只读审查五项强化后完整复跑核验（[pred_s3_report.md](results/research/performance_prediction/pred_s3_locked_test/pred_s3_report.md) · [figures/](results/research/performance_prediction/pred_s3_locked_test/figures/)）：

- **2024→2025 一次性锁定盲测核心指标**：归档 `128,766` 条逐行预测（全部标记 `model_prediction`）。统一 `PCI_standard` 上 **`M3-KG-STMTN` 取得最低 MAE = `1.6590`**（最低偏差 `+0.1461`），优于 `M0a-Persistence`（`1.6906`）、`M2-MaskedGRU`（`1.7270`）、`M1+K1`（`1.7328`，配对空间块 Bootstrap `ΔMAE = +0.0737 [+0.0509, +0.0957]`）与 `M1-Base`（`1.8668`）；`M3+M1-Hybrid` 取得最低统一 `PCI` **RMSE = `2.6636`**（$R^2 = 0.5436$）以及 **`Full-5` 合成 `PQI` 最低 MAE = `0.6527`**（同时领先 `RQI` `0.4785`、`SRI` `2.6101`）；外侧缺项车道 `PCI-Fallback`（`n = 2,780`）上 **`M3-KG-STMTN` 取得最低 MAE = `2.4801`**（相对 `M1+K1` 降低 `+0.2396 [+0.1912, +0.2859]`）。
- **知识消融、校准与跨路边界**：`K1`（统一 `PCI` `+0.1340`、`PCI-Fallback` `+0.3890`）、`K4`（统一 `PCI` `+0.0218`、`PCI-Fallback` `+0.0403`）与 `K3`（统一 `PCI` `+0.0250`、`PCI-Fallback` `+0.1136`，并将自然演变 `>2` 分反物理跳升率压至最低 **`2.46%`**）在盲测集均呈正向显著增益；80% 共形校准使 `M1+K1` 经验覆盖率达 `80.67%`、`M3+M1-Hybrid` 取得主模型最佳 Winkler 分数 `8.2415`；7 路 LORO 中 `M1+K1` 仍显著优于 `M1-Base`（`+0.0653 [+0.0359, +0.0948]`）并在老旧退化路线（云罗 `G2518`/`S51`）优于持续性，但受新开通满分平坦路线影响，全网微平均由 `M0a-Persistence` 领先（`1.6906` vs `1.9377`）。
- **测试与基线保护**：83 项预测与基线测试全部通过（`-W error::FutureWarning`），全部 6 份受保护冻结清单及 `Pred-S3` 清单（42 输入 / 27 输出）均 `drift=[]`。最终批次 **`Pred-S4`（可追溯预测推理服务封装、前瞻性适用规则预览与论文实验整理交付）** 待用户授权启动。

## 2026-12-07 性能预测层 Pred-S4 完成（预测层全阶段收官）

获授权完成路面性能预测层最终阶段 **`Pred-S4`**，在不触碰任何既有受保护封存文件的前提下实现只读可追溯预测服务、前瞻规范适用性规则预筛、Demo 前端「性能预测」工作区及硕士论文实验章节总装包，并通过 `review-astra` 跨模型只读审查八项强化后完整重打包与验收（[thesis_prediction_chapter_pack.md](results/research/performance_prediction/pred_s4_delivery/thesis_prediction_chapter_pack.md) · [api_documentation.md](docs/api_documentation.md)）：

- **跨期隔离推理制品与 2025 运营快照**：打包 `runtime_models_2023.pkl`（截至 2023 年结果拟合）与 `runtime_models_2024.pkl`（截至 2024 年结果拟合），4 个模型在验证窗与锁定测试窗各 11,706 条逐行回放的最大绝对误差分别仅为 `4.77e-6` 与 `6.68e-6`；构建 `2025` 运营前瞻快照（`14,744` 个单元：`Full-5` `8,925`、`PCI-Fallback` `5,819`，`K2` 违规为 `0`）、2023 缺次年检测补齐快照（`36` 个单元）及 `2020–2025` 实测轨迹表（`68,270` 条，热查询 `P95 < 5 ms`）。
- **统一 API、前瞻规则联动与 Demo 交互**：通过 [api.py](src/pavement_knowledge/prediction/api.py) 的 `create_unified_app` 扩展 `GET /api/v1/prediction_catalog`、`POST /api/v1/predict_performance` 与经哈希校验的 `/prediction/figures/{name}`，并在 [index.html](app/index.html) / [prediction_view.js](app/prediction_view.js) 交付「性能预测」工作区（支持 `2023/2024/2025` 基准年切换、`Full-5` 与 `PCI-Fallback` 自动/强制降级、情景指标覆盖重算、80% 共形区间 SVG 轨迹图、已审核规范规则前瞻预筛与一键回溯原始 Excel 检测证据）；所有预测与规则预筛均严格标记 `knowledge_kind = "model_prediction"`。
- **测试与全清单零漂移验收**：**136 项** 预测、知识 API 与基线保护测试全部通过（`-W error::FutureWarning`），全部 7 份既有封存清单与 `pred_s4_delivery/manifest.json`（242 输入 / 14 输出）均 `drift=[]`，`pavement_knowledge.duckdb` 与 `uv.lock` 字节未变。授权的 `Pred-S0`—`Pred-S4` 性能预测层全部收官。
