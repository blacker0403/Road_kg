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
