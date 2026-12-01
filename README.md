# 高速公路养护知识层研究 (Pavement Maintenance Knowledge Layer)

本项目服务于道路养护智能辅助决策硕士学位论文，聚焦**知识层研究**：多源工程数据治理、养护领域本体、时序知识图谱、规范与工法知识库、历史工程案例库、多源融合检索、适用性规则推理及其独立量化评价。

> **研究边界声明**：本期仅开展知识层研究，为后续性能预测模型与决策智能体预留标准数据与工具接口，不开发路面性能预测、养护效果因果推断、强化学习或多目标优化模型。实施规范详见 [AGENTS.md](AGENTS.md)、[docs/task_checklist.md](docs/task_checklist.md) 与 [docs/research_plan.md](docs/research_plan.md)。

## GitHub 配套版本

本仓库提供项目源码、研究方法、汇总结果和科研图件。原始工程文件、规范全文、逐条实验记录、原始证据回放、数据库、模型与索引由各自有权限的环境保管。公开目录使用非定位的工程示例。34 项本地图件中，公开版保留 31 项，其余是源文件定位图、既有工作台截图和规范原件封面。全文与历史产物链接适用于具备相应本地数据的环境。

安装依赖后，即可本地启动服务，从 [实验结果](http://127.0.0.1:8000/#experiments) 浏览公开图表和统计。工程查询、完整实验复现及依赖真实数据的集成测试需要另外配置受控数据和索引。

```powershell
uv sync --frozen
uv run --frozen python scripts/09_start_service.py serve
```

[汇总研究结果](results/route_a/p17/research_summary.md) · [论文主张与证据](results/route_a/p17/claim_evidence_matrix.csv) · [评价协议](docs/route_A_evaluation_protocol.md)

## P9 知识服务

P0—P9 已完成。本地服务提供道路档案、规范与案例检索、图谱路径、规则校核及来源追溯，可从同源演示页面查看真实数据。阶段验收、历史评价口径和可复现限制见[研究摘要](results/route_a/p17/research_summary.md)。

```powershell
uv sync --frozen
uv run --frozen python scripts/09_start_service.py doctor
uv run --frozen python scripts/09_start_service.py serve
```

默认本机地址为 [轻量演示](http://127.0.0.1:8000/) 和 [API 文档](http://127.0.0.1:8000/docs)。数据路径、本地 Neo4j、接口参数及分页定义见[知识服务说明](docs/api_documentation.md)。

## 目录结构

```text
.
├── AGENTS.md                        # 项目总控指令与不可违反的数据/知识约束
├── README.md                        # 项目说明与复现命令
├── pyproject.toml                   # Python 项目依赖定义 (uv 管理)
├── uv.lock                          # 依赖版本锁文件
├── .env.example                     # 环境变量配置模板（不含真实密钥）
├── configs/
│   ├── project.yaml                 # 路径、目录兼容及审计参数配置
│   ├── field_mapping.yaml           # P0 识别的 7 类 Excel 表与 DOCX 附表字段映射候选
│   └── standardization.yaml         # P1/P2 路段ID、枚举、结构材料与历史工法别名映射配置
├── data/
│   ├── raw/                         # 原始工程 Excel(127)、费用参考 DOCX(1)、汇总 MD(1)（严格只读）
│   ├── standard/                    # 规范原文目录（已登记 JTG 5210/5142/5110 等规范文件）
│   └── processed/                   # P1(13表) + P2(7表) 标准 Parquet 事实与映射文件
├── databases/
│   └── pavement_knowledge.duckdb    # 结构化工程事实与时空关联权威数据库（含主键约束）
├── src/pavement_knowledge/
│   ├── config.py                    # 配置加载与路径解析
│   ├── ingestion/                   # P0 内存流只读扫描、动态表头识别与来源定位
│   ├── preprocessing/               # P1 桩号/复合结构层/养护历史解析器与标准化入库流水线
│   ├── alignment/                   # P2 半开区间重叠和双时钟 as-of
│   ├── api/                         # P9 FastAPI 与共享 Python 知识服务
│   └── schemas/                     # 请求、响应、证据和分页契约
├── app/                             # P9 同源轻量演示
├── scripts/
│   ├── 00_audit_data.py             # P0 原始数据审计与来源索引构建
│   ├── 01_clean_standardize.py      # P1 多源数据清洗与 DuckDB/Parquet 标准化入库
│   ├── 02_align_spatiotemporal.py   # P2 百米单元主表构建与空间/时间关联
│   └── 09_start_service.py         # P9 启动、诊断、查询与流水线
├── tests/
│   ├── test_p0_audit.py             # P0 审计与原始文件 SHA-256 不变性测试
│   ├── test_p1_preprocessing.py     # P1 解析器边界与标准库抽样溯源测试
│   └── test_p2_alignment.py         # P2 半开区间、跨路线拦截、长度加权与 as-of 防泄漏测试
├── results/
│   ├── audit/                       # P0 审计清单、Schema JSON、问题表与报告
│   ├── preprocessing/               # P1 清洗报告、冲突明细与配置快照
│   └── alignment/                   # P2 空间匹配报告、时序关联报告与未匹配断面明细
└── docs/
    ├── task_checklist.md            # P0—P9 详细开发工作清单与验收标准
    ├── research_plan.md             # 科学问题、方法设计与科研实验方案
    ├── data_dictionary.md           # P1—P2 全表统一数据字典（主键/外键/粒度/枚举/单位）
    └── progress.md                  # 各阶段真实执行进度与验收记录
```

## 环境初始化与复现命令

```powershell
# 查看阶段执行计划
uv run --frozen python scripts/09_start_service.py pipeline --to-stage 8 --plan
# 复测规则、多跳及严格历史工程题
uv run --frozen python scripts/09_retest.py
# 运行全量测试
uv run --frozen pytest -ra
```
