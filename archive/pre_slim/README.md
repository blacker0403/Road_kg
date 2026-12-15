# 高速公路养护知识层研究 (Pavement Maintenance Knowledge Layer)

本项目服务于道路养护智能辅助决策硕士学位论文。仓库当前已交付四层递进式研究体系，严格区分**已冻结基线 / 线上本地服务**与**隔离科研升级（Phase 1–4）**：

1. **知识层（P0–P17 → v2 → v3 → `knowledge_v4`）**：涵盖多源数据治理、领域本体、时序与规范知识图谱、混合检索与规则推理；`knowledge_v4` 在隔离目录补充逐字规范锚点核验、D-S 信念/似然四区（`NEG/BND/POS_L1/POS_FULL`）筛查与单字段补测信息价值（VoI）。
2. **路面性能预测层（Pred-S0–S4 / 五年 Markov → `prediction_v2` / `markov_5yr_v2` → `prediction_v3`）**：基于年度因果截断开展双模式预测（五项齐备 `full_5` 与单指标降级 `pci_fallback`）；`prediction_v2` 完成广云 G80 异常 2025 年段清洗，`prediction_v3`（Phase 2b）在隔离目录验证三态退化与非对称前推加权联合 CQR。
3. **养护决策与项目组合层（S1 前置 → H0–H4 → `decision_v2`）**：`H0–H4` 构建确定性受控研究流，登记全网主基准为 `H4 = 9ade9a628cb8d594f43b4e3d`（覆盖 14,824 主网格、14,090 运营单元、388 预防候选）；`decision_v2`（Phase 3）在隔离目录提供 SMAA-2 排序及区间费用/连片/证据门槛帕累托组合优化。
4. **智能体与对话工作室（`agent_client` C1–C6/V2.2 → `agent_v3`）**：本地养护决策对话工作室（`8771` 端口）支持多轮连续取证、引用核验与假设试排；`agent_v3`（Phase 4）在隔离目录验证只读能力白名单、结构化十进制核验、253 轮离线配对回放与 45 题专家盲评包。

**明确超出范围与限制**：强化学习、养护措施因果效果推断、以及未经授权的自动行政审批、签发、派工或外部报送仍超出范围；所有模型预测均标记 `knowledge_kind = "model_prediction"`，参考价格不等于结算价，研究排序不构成行政批复。总控规范与红线见 [AGENTS.md](AGENTS.md)，快速接续上下文见 [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md)。

## GitHub 配套版本

本仓库提供项目源码、研究方法、汇总结果和科研图件。原始工程文件、规范全文、逐条实验记录、原始证据回放、数据库、模型与索引由各自有权限的环境保管。公开目录使用非定位的工程示例。34 项本地图件中，公开版保留 31 项，其余是源文件定位图、既有工作台截图和规范原件封面。全文与历史产物链接适用于具备相应本地数据的环境。

安装依赖后，即可本地启动服务，从 [实验结果](http://127.0.0.1:8000/#experiments) 浏览公开图表和统计。工程查询、完整实验复现及依赖真实数据的集成测试需要另外配置受控数据和索引。

```sh
uv sync --frozen
uv run --frozen python scripts/knowledge_service.py serve
```

[汇总研究结果](results/research/research_delivery/research_summary.md) · [论文主张与证据](results/research/research_delivery/claim_evidence_matrix.csv) · [评价协议](docs/independent_evaluation_protocol.md)

## 本机可运行服务（线上 / 演示入口）

### 1. 统一知识、预测与年度工作台（端口 `8000`）

[scripts/knowledge_service.py](scripts/knowledge_service.py) 的 `serve` 命令默认挂载 S1 统一决策服务工厂 `pavement_knowledge.prediction_v2.decision_api:create_decision_app`，在同一端口提供 `/api/v1/*` 知识图谱与检索、`/api/v2/*` 因果截断与质量隔离预测预筛（含 `knowledge_v3` 规则引擎）、`/#prediction` 性能预测工作区及 `/annual/` 年度计划页面。

```sh
.venv/bin/python scripts/knowledge_service.py doctor
.venv/bin/python scripts/knowledge_service.py serve
```

- 启动需使用已安装 `prediction` 附加依赖的环境（如根 `.venv` 或 `environments/agent/.venv`；缺预测依赖时会自动降级为仅旧版路由）。
- 启动后应核验 `GET http://127.0.0.1:8000/api/v2/health` 返回 `decision_contract == "s1"` 与 `status == "ok"`。
- 默认地址：[轻量演示](http://127.0.0.1:8000/) · [性能预测工作区](http://127.0.0.1:8000/#prediction) · [API 文档](http://127.0.0.1:8000/docs)。
- 说明文档：[接口与 S1 契约](docs/api_documentation.md) · [规范知识图谱](docs/standard_graph.md) · [输入数据预处理说明](docs/prediction_input_preprocessing.md) · [Pred-S4 论文实验整理](results/research/performance_prediction/pred_s4_delivery/thesis_prediction_chapter_pack.md)。

### 2. 本地养护决策对话工作室（端口 `8771`）

面向道路养护业务的中文多轮对话客户端（C1–C5 + C6 后 V2.2 修订），只读挂接登记 H4 版本 `9ade9a628cb8d594f43b4e3d`（提供 15 项基础工具与 14 项专业只读工具，研究副本与假设试排不写回 H1–H4）。

```sh
environments/agent/.venv/bin/python -B scripts/maintenance_client.py
# 纯离线仅保留本地业务工具（不触发远程模型）：
environments/agent/.venv/bin/python -B scripts/maintenance_client.py --local-only
```

macOS 也可使用 [scripts/start_maintenance_client.command](scripts/start_maintenance_client.command) 启动。说明文档：[工作室使用指南](docs/maintenance_client.md) · [C1–C6 交付记录](docs/agent_client_plan/delivery.md)。

## 隔离研究升级流水线（Phase 1–4，未替换线上服务）

以下四个阶段均在独立版本化目录开发与验证，不触碰线上 `8000` / `8771` 服务或任何受保护历史清单：

| 阶段 | 研究主题 | 运行入口 | 核心报告与产物 |
|---|---|---|---|
| Phase 1 · `knowledge_v4` | 逐字原文锚点审计、D-S 信念/似然四区筛查与单字段 VoI 排序 | [run_knowledge_v4_pipeline.py](scripts/knowledge_v4/run_knowledge_v4_pipeline.py) | [knowledge_v4_report.md](results/research/knowledge_v4/knowledge_v4_report.md) |
| Phase 2b · `prediction_v3` | 三态退化、非对称前推加权联合 CQR 与 14,090 单元运行预测 | [run_pred_v3_experiments.py](scripts/prediction_v3/run_pred_v3_experiments.py) | [pred_v3_report.md](results/research/prediction_v3/pred_v3_report.md) |
| Phase 3 · `decision_v2` | SMAA-2 排序、区间费用与连片/Bel 门槛帕累托组合优化 | [run_decision_v2_pipeline.py](scripts/decision_v2/run_decision_v2_pipeline.py) | [decision_v2_report.md](results/research/decision_v2/decision_v2_report.md) |
| Phase 4 · `agent_v3` | 只读能力白名单、结构化十进制核验、253 轮离线配对回放与 45 题专家盲评包 | [run_agent_v3_pipeline.py](scripts/agent_v3/run_agent_v3_pipeline.py) | [agent_v3_report.md](results/research/agent_v3/agent_v3_report.md) |

## Python 环境与零漂移红线

1. **三套 Python 虚拟环境分工**：
   - 根 `.venv`：绑定受保护的根 [uv.lock](uv.lock)，用于核心知识库、图谱、v1/v2 预测与 `8000` 服务（`uv sync --frozen`）。
   - `environments/agent/.venv`：绑定 [environments/agent/pyproject.toml](environments/agent/pyproject.toml)，用于 `H0–H4`、对话工作室（`8771`）及 `Phase 1–4` 流水线与测试（`uv sync --project environments/agent --python 3.12 --locked --extra prediction`）。
   - `.venv-embedding`：用于常驻 Apple Silicon MPS `bge-m3` / `bge-reranker-v2-m3` 编码与重排服务。
2. **受保护清单零漂移（Zero-Drift）**：
   - [manifest_guard.py](src/pavement_knowledge/audits/manifest_guard.py) 守卫 9 份核心清单共 830 项文件；任何改动后均须保持 `drift=[]`。
   - [data/benchmark/knowledge_v3_unexposed/manifest.json](data/benchmark/knowledge_v3_unexposed/manifest.json) 额外锁定 [app/index.html](app/index.html)、`databases/pavement_knowledge.duckdb` 与人类盲审空白模板；前端增量仅允许通过 JS 挂载（禁止修改 `app/index.html`）。
   - `Phase 2b / 3 / 4` 及 `C6` 交付清单同样需在未授权时保持只读不变。
3. **测试与进程隔离注意**：运行 `pytest` 时建议传入 `--basetemp=/private/tmp/...` 与 `-W error::FutureWarning`；若宿主机已有进程占用 `databases/p7_index/qdrant/.lock`，请勿强杀宿主进程，测试旧检索路由时应复制索引至临时目录并通过 `PK_RETRIEVAL_INDEX_DIR` 隔离。

## 项目结构与入口

| 目录或文件 | 用途 |
|---|---|
| [AGENTS.md](AGENTS.md) | 项目总控规范、数据/知识约束与科研反防御性编程原则 |
| [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) | Agent 接续上下文（含顶部当前状态速览与全阶段历史流水） |
| [交接文档.md](交接文档.md) | 截至 2026-12-13 的开发/科研交接手册（结构、指标、坑点与待办） |
| [docs/progress.md](docs/progress.md) | 全周期阶段索引与逐阶段实测记录、命令及验收数据 |
| [docs/task_checklist.md](docs/task_checklist.md) | P0—P17 历史开发与验收工作清单 |
| [src/pavement_knowledge/](src/pavement_knowledge/) | 核心源码：基础/v1（`ingestion`、`preprocessing`、`alignment`、`ontology`、`knowledge_extraction`、`graph`、`cases`、`retrieval`、`reasoning`、`evaluation`、`prediction`、`api`、`llm`）与演进包（`audits`、`knowledge_v3`、`knowledge_v4`、`prediction_v2`、`prediction_v3`、`decision_v2`、`agent`、`agent_evaluation`、`agent_client`、`agent_client_evaluation`、`agent_v3`） |
| [scripts/](scripts/) | 入口脚本：`knowledge_service.py`、`maintenance_client.py`、`build/`、`experiments/`、`prediction/`、`audits/`、`knowledge_v3/`、`knowledge_v4/`、`prediction_v2/`、`prediction_v3/`、`decision_v2/`、`agent_v3/` 及 `agent_h1.py`–`agent_h4.py` |
| [configs/](configs/) | 字段/术语/权重配置及 `research/`、`prediction/`、`prediction_v2/`、`prediction_v3/`、`knowledge_v3/`、`knowledge_v4/`、`decision_v2/`、`agent/`、`agent_v3/` |
| [app/](app/) | `8000` 端口静态前端（`index.html`、`prediction_view.js`、`prediction_v2_panel.js`、`annual_plan.js` 等）与 `8771` 工作室前端（`app/maintenance/`） |
| [environments/agent/](environments/agent/) | Agent / 对话工作室 / Phase 1–4 独立虚拟环境定义与锁文件 |
| [results/evaluation/](results/evaluation/) | P8 封存基线与统计 |
| [results/research/](results/research/) | 按研究主题与阶段组织的专项实验结果、图表与交付清单 |
| [docs/setup/](docs/setup/) | [Windows](docs/setup/windows.md) 与 [macOS](docs/setup/macos.md) 建库教程 |

历史文档中的路线 A 对应知识层深化研究，P10—P17 专项结果位于以下 `results/research/` 子目录：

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

规范语料的独立 Neo4j 图谱与配套 Qdrant 快照见[规范知识图谱](docs/standard_graph.md)。

## 常用验证与复现命令

```sh
# 1. 核验 9 份核心受保护清单零漂移（830 项）
environments/agent/.venv/bin/python -B -c 'from pathlib import Path; from pavement_knowledge.audits.manifest_guard import verify_all_protected_manifests; r = verify_all_protected_manifests(Path(".")); assert r["all_intact"], r; print("OK:", sum(v["checked"] for v in r["manifests"].values()))'

# 2. 查看阶段构建计划 / 复测历史基线
uv run --frozen python scripts/knowledge_service.py pipeline --to-stage 8 --plan
uv run --frozen python scripts/experiments/retest_legacy_baseline.py

# 3. 复跑 Phase 1–4 隔离研究流水线（只读依赖已生成产物）
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/knowledge_v4/run_knowledge_v4_pipeline.py
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/prediction_v3/run_pred_v3_experiments.py
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/decision_v2/run_decision_v2_pipeline.py
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/agent_v3/run_agent_v3_pipeline.py

# 4. 运行 Phase 1–4 与核心回归联合测试（建议加 --basetemp 与 -W error::FutureWarning）
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B -m pytest \
  -p no:cacheprovider --basetemp="/private/tmp/roadkg-check" --tb=short -W error::FutureWarning \
  tests/agent_v3 tests/agent_client tests/decision_v2 tests/prediction_v3 \
  tests/knowledge_v4 tests/audits tests/test_baseline_preservation.py
```
