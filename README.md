# 高速公路养护辅助决策研究

本仓库保存硕士论文的研究代码、验证入口和本地工作台。2026-12-15 经项目负责人授权，历史系统与实验移入 [archive](archive/ARCHIVE_MANIFEST.md)。当前运行目录只保留下列七个研究包和 [共享核心](src/pavement_knowledge/core/)。

## 项目结构与入口

| 阶段 | 研究包 | 研究内容与交付 |
|---|---|---|
| A | [knowledge_v4_1](src/pavement_knowledge/knowledge_v4_1/) | [规范逐字核验、分层筛查、补测组合与图证据打包](results/research/knowledge_v4_1/knowledge_v4_1_report.md) |
| B | [prediction_v3_1](src/pavement_knowledge/prediction_v3_1/) | [年度概率预测、区间校准与五年路网包络](results/research/prediction_v3_1/pred_v3_1_report.md) |
| B 诊断 | [prediction_v3_2](src/pavement_knowledge/prediction_v3_2/) | [潜在 PCI、检测波动及养护情景](results/research/prediction_v3_2/pred_v3_2_report.md)，独立预览 |
| C | [decision_v3](src/pavement_knowledge/decision_v3/) | [寿命周期费用、SMAA-2 排序、连续施工组合和六张台账](results/research/decision_v3/decision_v3_report.md) |
| D | [research_v3_ui](src/pavement_knowledge/research_v3_ui/) | [只读研究台](app/research_v2/)与[界面验收](results/research/ui_audit_v3/ui_audit_v3_report.md) |
| E | [thesis_evaluation_v3](src/pavement_knowledge/thesis_evaluation_v3/) | [消融、统计检验、论文图与双轨盲评](results/research/thesis_evaluation_v3/thesis_evaluation_v3_report.md) |
| F | [agent_v5](src/pavement_knowledge/agent_v5/) | [V5.2 对话工作台](app/agent_v5/)、工程工具、[评测与验收](docs/progress.md#agent-v5-standalone-20261216) |

配置、入口、测试分别位于 `configs/`、`scripts/`、`tests/`。D 使用 `scripts/research_v3_workbench.py` 和 `scripts/audit_research_v3_ui.py`。研究报告在 `results/research/`，D 的结果目录名为 `ui_audit_v3`。原始工程资料、规范、模型、账本、逐条实验及部分归档只在授权的本地环境可用。仅检出 Git 仓库无法复现实测数据。

## 本机运行

研究、Agent、预测、嵌入和重排共用根目录 `.venv`。在仓库根目录用 uv 和 Python 3.12 安装。macOS 上 LightGBM 还需要 OpenMP，缺少时先运行 `brew install libomp`。本地 BGE 权重单独存放，日常启动工作台无需加载它们。

```sh
uv sync --locked
uv pip check --python .venv/bin/python
```

### UI 启动命令

在仓库根目录执行，按需启动任一工作台，无需激活虚拟环境。如需同时使用，分别在两个终端运行。启动后点击对应链接，按 `Ctrl+C` 停止当前终端的服务。

**只读研究台** · [http://127.0.0.1:8780/research_v2/](http://127.0.0.1:8780/research_v2/)

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/research_v3_workbench.py
```

在本机查看知识筛查、路面预测和养护方案。可在命令末尾加 `--data-root <独立路网发布目录>` 切换路网。[健康检查](http://127.0.0.1:8780/api/v3_research/health) · [路网摘要](http://127.0.0.1:8780/api/v3_research/network_meta)

**Agent V5.2 对话工作台** · [http://127.0.0.1:8782/agent_v5/](http://127.0.0.1:8782/agent_v5/)

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/agent_v5/run_agent_v5_server.py --port 8782 --mode live --profile pro
```

工作台和命令行默认使用 Pro。可在工作台选择 Standard 或本地离线模式。模型、思考强度和输出上限见 [V5 配置](configs/agent_v5/agent_v5.yaml)。`deepseek-v4-pro` 是外部模型名称。在线对话可能产生费用，发送“你是什么模型？”仅在本地核对配置。[健康检查](http://127.0.0.1:8782/api/v5/health)

离线试用时，先停掉同端口的服务或选择其他端口。以下命令使用新建的临时会话、项目及账本目录，并关闭追踪。

```sh
PYTHONPATH=.:src uv run --locked python -B scripts/agent_v5/run_agent_v5_server.py --port 8782 --mode offline --no-trace --db-dir "$(mktemp -d /private/tmp/roadkg-v5.XXXXXX)"
```

### 主线核验与命令行帮助

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src
uv run --locked python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
uv run --locked python -B scripts/agent_v5/cli_chat.py --help
```

- V5.2 已独立运行。会话和方案保存在 `databases/agent_v5/`。旧 Agent 服务、CLI、页面和对照脚本已从主线移除，历史发布的核验材料见[迁移摘要](archive/pre_agent_v5_standalone_20261216/SHA256SUMS)。
- 旧版 8000 和 8771 服务以及 H1–H4 流程已归档。历史报告中的相对路径按[迁移表](archive/relocations.json)查找。日常运行无需把旧源码加入 Python 搜索路径。

## 数据与复现

事实库 `databases/pavement_knowledge.duckdb` 只读。[V5 模型加载器](src/pavement_knowledge/agent_v5/model_bundle.py)直接读取原位封存的 `databases/agent_v4/models/forecast_bundle_2024.pkl`。该目录仅承载受控资产，运行时无需旧版代码。[运行输入](data/operational_inputs/README.md)保留登记单元、评估、规范条款和历史候选池。研究台和 Agent 仍使用 `data/prediction_v2/` 中的观测、训练面板、特征与供体。历史对照、题集、轨迹及原清单由分析脚本从归档读取。

主线和已发布实验证据分别校验。原清单中的旧文件名保持不变，使用 [core/manifests.py](src/pavement_knowledge/core/manifests.py) 定位原件。若需重跑实验，请在独立副本操作，保留原清单与盲评母版。外部评阅、跨路网精度和养护因果效果仍需独立证据。参考费用和研究排序仅供决策讨论。

**回放输出**。A、B、C、D 和独立 PCI 诊断各次运行均需指定独立的新目录或空目录，如 `--out "$(mktemp -d /private/tmp/roadkg-replay.XXXXXX)"`。结果在该目录下沿用 `results/research/` 和 `data/` 的相对布局。D 的 `--before` 按当前工作区核对。F 的离线回放和模拟 HTTP 回放分别写入同一新批次的不同子目录。以下命令不调用外部模型。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src
run_dir="$(mktemp -d /private/tmp/roadkg-v5-eval.XXXXXX)"
uv run --locked python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode offline --split all --out "$run_dir"
uv run --locked python -B scripts/agent_v5/run_agent_v5_evaluation.py --mode mock --split all --out "$run_dir"
uv run --locked python -B scripts/prediction_v3_2/run_v5_acceptance.py --out "$run_dir/pci"
uv run --locked python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v5
```

[接续速览](PROJECT_CONTEXT.md) · [交接手册](交接文档.md) · [研究计划](docs/research_plan.md) · [进度与验证](docs/progress.md) · [归档与恢复](archive/ARCHIVE_MANIFEST.md)
