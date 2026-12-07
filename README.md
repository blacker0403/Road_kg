# 高速公路养护知识层研究 (Pavement Maintenance Knowledge Layer)

本项目服务于道路养护智能辅助决策硕士学位论文，聚焦**知识层研究**：多源工程数据治理、养护领域本体、时序知识图谱、规范与工法知识库、历史工程案例库、多源融合检索、适用性规则推理及其独立量化评价。

> **研究边界声明**：本期仅开展知识层研究，为后续性能预测模型与决策智能体预留标准数据与工具接口，不开发路面性能预测、养护效果因果推断、强化学习或多目标优化模型。实施规范详见 [AGENTS.md](AGENTS.md)、[docs/task_checklist.md](docs/task_checklist.md) 与 [docs/research_plan.md](docs/research_plan.md)。

## GitHub 配套版本

本仓库提供项目源码、研究方法、汇总结果和科研图件。原始工程文件、规范全文、逐条实验记录、原始证据回放、数据库、模型与索引由各自有权限的环境保管。公开目录使用非定位的工程示例。34 项本地图件中，公开版保留 31 项，其余是源文件定位图、既有工作台截图和规范原件封面。全文与历史产物链接适用于具备相应本地数据的环境。

安装依赖后，即可本地启动服务，从 [实验结果](http://127.0.0.1:8000/#experiments) 浏览公开图表和统计。工程查询、完整实验复现及依赖真实数据的集成测试需要另外配置受控数据和索引。

```powershell
uv sync --frozen
uv run --frozen python scripts/knowledge_service.py serve
```

[汇总研究结果](results/research/research_delivery/research_summary.md) · [论文主张与证据](results/research/research_delivery/claim_evidence_matrix.csv) · [评价协议](docs/independent_evaluation_protocol.md)

## P9 知识服务

P0—P9 已完成。本地服务提供道路档案、规范与案例检索、图谱路径、规则校核及来源追溯，可从同源演示页面查看真实数据。阶段验收、历史评价口径和可复现限制见[研究摘要](results/research/research_delivery/research_summary.md)。

```powershell
uv sync --frozen
uv run --frozen python scripts/knowledge_service.py doctor
uv run --frozen python scripts/knowledge_service.py serve
```

默认本机地址为 [轻量演示](http://127.0.0.1:8000/) 和 [API 文档](http://127.0.0.1:8000/docs)。数据路径、本地 Neo4j、接口参数及分页定义见[知识服务说明](docs/api_documentation.md)。

## 项目结构与入口

| 目录或文件 | 用途 |
|---|---|
| [scripts/knowledge_service.py](scripts/knowledge_service.py) | 启动 Demo、诊断依赖并运行建库流水线 |
| [scripts/build/](scripts/build/) | 审计原始资料、清洗与对齐、提取知识、构建图谱、案例和检索索引 |
| [scripts/experiments/](scripts/experiments/) | 运行对照实验、鲁棒性检查和科研交付验证 |
| [configs/research/](configs/research/) | 独立评价协议与证据路由配置 |
| [results/evaluation/](results/evaluation/) | P8 封存基线与统计 |
| [results/research/](results/research/) | 按研究主题组织的专项结果 |
| [docs/setup/](docs/setup/) | [Windows](docs/setup/windows.md) 与 [macOS](docs/setup/macos.md) 的建库教程 |
| [docs/task_checklist.md](docs/task_checklist.md) | P0—P17 的任务与验收清单 |

脚本和目录采用英文小写和下划线，按用途命名。例如 P4 的知识提取入口是 [scripts/build/extract_knowledge.py](scripts/build/extract_knowledge.py)。历史文档中的路线 A 对应知识层深化研究，专项文件位于以下主题目录。阶段号用于对应实验设计、历史快照和验收标准。

| 原阶段 | 专项目录 |
|---|---|
| P10 | baseline_validation |
| P11 | spatiotemporal_alignment |
| P12 | graph_reasoning |
| P13 | case_retrieval |
| P14 | standard_retrieval |
| P15 | knowledge_fusion |
| P16 | credibility_and_robustness |
| P17 | research_delivery |

公开版提供汇总数据和科研图表。使用受控资料重建及复跑的步骤见安装教程。

规范语料的独立 Neo4j 图谱与配套 Qdrant 快照见[规范知识图谱](docs/standard_graph.md)。

## 环境初始化与复现命令

```powershell
# 查看阶段执行计划
uv run --frozen python scripts/knowledge_service.py pipeline --to-stage 8 --plan
# 复测规则、多跳及严格历史工程题
uv run --frozen python scripts/experiments/retest_legacy_baseline.py
# 运行全量测试
uv run --frozen pytest -ra
```
