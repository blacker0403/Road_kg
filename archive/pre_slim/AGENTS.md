# 高速公路养护知识层研究：项目总控指令

## 1. 研究目标与范围

本项目服务于道路养护智能辅助决策硕士学位论文。已完成的知识层包含多源工程数据治理、养护领域本体、时序知识图谱、规范与工法知识库、历史工程案例库、多源融合检索、适用性规则推理及其量化评价，作为路面性能预测层的冻结基础。

在冻结知识层与授权的路面性能预测层（Pred-S0—Pred-S4，含五项齐备时的 `PCI_standard/RQI/RDI/PBI/SRI` 联合预测及 JTG 5210—2018 确定性合成 `PQI`，以及基准年辅助指标缺测时自动切换的 `PCI_standard` 单指标预测）基础上，项目已按阶段授权完成：五年路网马尔可夫规划（`markov_5yr_planning`）、F0 只读审计与 Batch 2–4 整改（`knowledge_v3`、`prediction_v2`、`markov_5yr_v2`）、S1 决策前置契约、确定性养护决策工作流（`H0–H4`）、本地养护决策对话工作室（`agent_client` C1–C6/V2.2）以及隔离科研升级 Phase 1–4（`knowledge_v4`、`prediction_v3`、`decision_v2`、`agent_v3`）。强化学习、养护措施因果效果推断，以及未经人工授权与复核的自动行政审批、工程签发、现场派工与外部报送仍超出范围。

先阅读 `PROJECT_CONTEXT.md` 顶部「当前状态速览」与 `交接文档.md` 了解当前版本边界，再按需查阅 `docs/progress.md`、`docs/task_checklist.md`（P0—P17 历史实施与验收依据）及 `docs/research_plan.md`（研究方法与实验设计）。若发现文档与实测矛盾或数据不足，应在进度报告中明确说明，不擅自捏造事实。

## 2. 数据背景

现有《历年路段养护与检测数据汇总.md》记载：5个资料目录、7条高速公路路段，路线里程448.382 km；127份 Excel（109份年度评定表、18份基础资料表）及1份《养护措施费用.docx》；检测覆盖2020—2025年（河惠莞2021—2025年）；原表累计136,370行，养护标注归并52组。这些是汇总文件中的统计口径，不等于最终有效独立样本或工程数量。必须以实际原始文件核验。

七条路段：广云 G80、云罗 S51、云罗 G2518、新博 G0422、新阳东 S14、新阳西 S14、河惠莞 S6。不同路线或管理区段不得因名称相似而合并。

## 3. 推荐技术路线与环境分工

Python + uv；openpyxl/pandas（必要时 Polars）；Parquet + DuckDB 保存规范化工程事实；Neo4j 表达实体关联及图谱查询；Qdrant + BM25 保存和检索规范、工法与案例文本；可配置的中文/多语言 embedding（如 BGE-M3）和可选 reranker；Python + YAML/JSON 规则引擎；Pydantic、FastAPI、LangGraph；可选 Streamlit/Plotly 演示，Matplotlib 论文绘图，pytest 自动测试。数据库、模型名称、权重及路径均通过配置管理；尊重已有仓库和环境，不强制重建。只有进入相应阶段才安装或启动需要的服务。外部服务不可用时明确标记未执行项，不伪造运行结果。

当前仓库维护三套虚拟环境，各司其职、不得混改锁文件：
- 根 `.venv`（对应冻结的根 `uv.lock`）：运行核心建库、知识检索、v1/v2 预测与 `8000` 端口统一服务。
- `environments/agent/.venv`（对应 `environments/agent/pyproject.toml` 与独立 `uv.lock`）：运行 `H0–H4`、`agent_client`（`8771` 端口）及隔离升级 `Phase 1–4`（`knowledge_v4`、`prediction_v3`、`decision_v2`、`agent_v3`）。
- `.venv-embedding`：用于常驻 Apple Silicon MPS `bge-m3` / `bge-reranker-v2-m3` 编码重排服务。
- 运行 `pytest` 时统一传入 `--basetemp=/private/tmp/...` 与 `-W error::FutureWarning`，避免仓库根产生临时污染或漏检 pandas 弃用警告；存在外部进程占用 `databases/p7_index/qdrant/.lock` 时禁止强杀宿主机服务，应通过副本与 `PK_RETRIEVAL_INDEX_DIR` 隔离运行测试。

## 4. 阶段与执行顺序

| 阶段 | 任务 |
|---|---|
| P0 | 原始数据审计与来源索引 |
| P1 | 多源数据清洗与标准化 |
| P2 | 空间区间匹配与时间关联 |
| P3 | 领域本体、Schema 与校验 |
| P4 | 规范、病害、工法、费用和规则知识库 |
| P5 | 时序养护知识图谱与查询 |
| P6 | 工程区间级与百米单元级案例库 |
| P7 | 多源知识融合检索与规则推理 |
| P8 | 独立评价、对比、消融和敏感性实验 |
| P9 | 知识服务接口、轻量演示与交付 |
| Pred-S0 | 预测协议、双模式面板、时间切分与泄漏审计 |
| Pred-S1 | 持续性、分层漂移、自回归与 GBDT 基线，K1/K2 消融及验证集校准 |
| Pred-S2 | 神经预测模型与 K3/K4 知识增强消融 |
| Pred-S3 | 解封 2024→2025 测试集，进行锁定比较、区间校准评价及稳健性检验 |
| Pred-S4 | 可追溯预测交付及论文实验整理 |
| Markov-5yr / F0 | 五年路网级非齐次马尔可夫衰减预测与 F0 零漂移只读设计审计 |
| Batch 2–4 | 知识层 `knowledge_v3`、预测层 `prediction_v2`（含广云异常 2025 年段清洗）、`markov_5yr_v2` 与统一 S1 前置契约 |
| H0–H4 | 养护 Agent 运行基础、全网对账、技术状况与需求分析、投资组合及动态项目库与年度建议 |
| Client C1–C6 / V2.2 | 本地养护决策对话工作室连续会话、数值引用核验、动态编排、假设试排、专业调查与冻结多轮评价 |
| Phase 1–4（隔离研究） | `knowledge_v4`、`prediction_v3`（Phase 2b）、`decision_v2`（SMAA-2/帕累托）、`agent_v3`（结构化交付与离线回放） |

每次只执行用户授权的阶段，完成该阶段验收后更新 `docs/progress.md`，列明实际命令、产物、统计、测试结果、阻塞事项和下一阶段依赖。发现非关键缺陷，保留待核实记录并继续其他可执行任务；关键数据或规则缺失时停止受影响的功能而非虚构填充。未经用户要求不启动下一阶段。

长周期项目的接续状态见 `PROJECT_CONTEXT.md`（启动工作前先读顶部速览）。开始综合变更前读取，完成时更新。

## 5. 不可违反的数据与知识约束

- 原始文件只读；所有生成产物另存。敏感工程资料默认本地处理，不擅自上传原始数据或规范到外部 API。
- 以原始资料为事实来源，汇总 MD 仅用于定位、核对；缺失原始文件时记录缺失，不能将汇总行伪装为百米实测。
- 每条工程事实保留稳定 ID、原文件/工作表/行列、原始值、清洗转换版本；规则保留规范版本、条款、页码或表格位置、原文、适用范围与审核状态。
- 区分空值、实测零值、未检测、未提供、不可用、冲突；不将空白养护历史视为未养护。
- 区分检测时间、养护标注年份、施工日期、资料所属年份、资料实际可用时间；年份相同不意味着施工与检测先后明确。不能利用未来知识进行历史回测；资料可用时间未知的记录不得声称当时已知。
- 保留原始空间粒度、方向、车道、桩号区间和匹配证据；不可把道路级/方向级交通量或 MQI 假称为百米车道实测值。
- 不合并不同 PCI 口径；区分沥青和水泥路面、原始评分和重算评分、修补痕迹和养护事件。
- 重复养护标注应保留所有证据；连续区间仅为候选工程，不代表独立合同或已确认施工。
- 参考价格/寿命不是实际结算价格/实测寿命；观测前后变化不是因果养护效果。
- 严格区分规范规则、历史工程事实、描述性统计、推断性知识；历史采用不等于规范适用，适用不等于最优。
- 不编造规范条款、数值阈值、工法适用条件或实验数据。未审核规则不得启用；必要条件未知时返回信息不足，冲突时保留冲突。
- 不硬编码固定节点、决策变量、工法种类或文件数量；允许配置扩展。
- 预测层以 `read_only=True` 消费工程事实 DuckDB。所有预测标记 `knowledge_kind = "model_prediction"`，禁止回写为实测事实。
- 预测特征以 `as_of_year = t` 作年度因果截断：`traffic_year <= t`，历史滞后和滚动统计只使用 `<= t` 的观测，空间邻居只取 `t` 年。历史案例先验要求 `after_eval_year <= t`，并排除查询所在路线及 1 km 空间块。年度截断与资料实际可用时间分别记录。
- 2024→2025 为冻结测试集。Pred-S0 只构建并封存该切分，Pred-S1 和 Pred-S2 禁止读取其中的样本或标签用于拟合、校准、选择或评分，直至 Pred-S3 获授权解封。
- **受保护清单零漂移（Zero-Drift）**：[manifest_guard.py](src/pavement_knowledge/audits/manifest_guard.py) 校验的 9 份核心保护清单（830 项）、`data/benchmark/knowledge_v3_unexposed/manifest.json`（锁定 `app/index.html`、`databases/pavement_knowledge.duckdb` 与人类盲审空白表）及各阶段封存/交付清单须始终保持 `drift=[]`；未获授权禁止篡改受保护基线或替换线上服务入口。
- **外部模型账本与盲评隔离**：各实验批次外部 LLM SQLite 账本与调用额度严格隔离，禁止跨用途复用或重置额度，禁止外发原始表格与规范全文；所有待独立道路工程师盲评的空白工作表与密封密钥不得自行填写、修改或解盲。

## 6. 工程规范与评价

统一主键与外键；数据源文件哈希、构建版本及配置快照可追踪；图谱/索引增量更新可重复执行而不产生重复记录。DuckDB 为结构化事实权威来源，Neo4j 与 Qdrant 为由同一版本数据构建的索引/关联层；不得各自维护冲突事实。

关键逻辑单元测试覆盖解析、区间重叠、去重、日期不确定性、规则边界、缺失值及冲突；集成测试覆盖从原始行到知识检索证据的完整链路。随机过程记录种子。凭据存放于环境变量，使用 `.env.example`，不提交密钥。实验保留逐条结果、配置、脚本及真实图表；正式测试集固定，避免同一工程相邻单元泄漏。人工或独立规则复核相关性标签，不以待测算法生成的得分作为标准答案。

## 7. 建议目录

当前入口、命名和阶段对应关系见 [README.md](README.md#项目结构与入口)。新增脚本和目录按功能使用英文小写与下划线。科研阶段编号用于实验标识和追溯。

```text
Road_kg/
├── AGENTS.md
├── PROJECT_CONTEXT.md       # Agent 接续状态速览与历史流水
├── 交接文档.md              # 全面开发/科研交接手册
├── README.md
├── pyproject.toml
├── uv.lock                  # 根环境锁文件（冻结）
├── .env.example
├── environments/
│   └── agent/               # Agent / 客户端 / Phase 1-4 独立环境与锁文件
├── configs/                 # 基础配置及 knowledge_v3/v4, prediction/v2/v3,
│                            # decision_v2, agent, agent_v3, research 等专项配置
├── data/
│   ├── raw/                 # 用户提供的原始资料与汇总说明，只读
│   ├── standard/            # 用户提供或核实的规范原文与核验节选
│   ├── intermediate/
│   ├── processed/
│   ├── benchmark/
│   └── prediction{,_v2,_v3}/
├── ontology/                # 实体、关系、属性、分类、已审核规则与条款边
├── src/pavement_knowledge/  # ingestion, preprocessing, alignment, ontology,
│                            # knowledge_extraction, graph, cases, retrieval,
│                            # reasoning, evaluation, prediction, schemas, api, llm,
│                            # audits, knowledge_v3, knowledge_v4, prediction_v2,
│                            # prediction_v3, decision_v2, agent, agent_evaluation,
│                            # agent_client, agent_client_evaluation, agent_v3
├── scripts/                 # knowledge_service.py, maintenance_client.py, build/,
│                            # experiments/, prediction/, audits/, agent_h1..h4.py,
│                            # knowledge_v3/v4, prediction_v2/v3, decision_v2, agent_v3
├── tests/
├── app/                     # 8000 统一前端（index.html 锁定）及 maintenance/ 8771 前端
├── databases/               # DuckDB（只读权威事实）、p7_index{,_v2}、agent* SQLite
├── results/                 # evaluation/ 及 research/ 各阶段报告、实验产物与 figures
└── docs/
    ├── task_checklist.md
    ├── research_plan.md
    ├── progress.md
    ├── maintenance_client.md
    ├── data_dictionary.md
    ├── ontology_design.md
    ├── methodology.md
    ├── experiment_design.md
    └── api_documentation.md
```

路径为建议，实际仓库已有布局时兼容处理并记录决定。不要创建无意义的占位文件冒充成果。

## 8. 首次执行指令

读取现有仓库、上述两个配套文档和实际原始数据，先完成 P0：扫描文件、识别表头字段、建立来源索引、审计缺失与冲突、搭建最小项目框架并运行测试。若原始资料不存在，仅做可证实的目录审计，明确缺少什么，不宣称已完成清洗。输出 P0 阶段报告并停止，等待用户授权 P1。

## 9. 科研建模与反防御性编程原则（Anti-Defensive Research Principles）

在本仓库开展知识图谱推理、路面性能预测、养护决策排序及智能体交互升级时，须严格遵守以下原则：

1. **禁止“一缺全否”的工程摊手（No All-or-Nothing Veto on Partial Data）**：遇到非致命字段缺失（如缺少项目级弯沉、钻芯厚度或官方权重尚未唯一确定）时，禁止返回全空、`rank=None`、`mri=None` 或全盘 `insufficient_data`。必须输出**分层状态（L1 网级初筛 / L2 项目级核验 / L3 施工设计）**或**定量不确定性表达**（如 D-S 信念/似然区间 $[Bel, Pl]$、非对称联合共形区间、经验贝叶斯收缩估计、SMAA 排名可接受指数 $b_i^r$ 与最小补测集 VoI）。
2. **数据诚实 ≠ 功能瘫痪（Epistemic Honesty Without Functional Paralysis）**：保留“参考单价 ≠ 结算价”“研究排序 ≠ 行政批复”的**单处元数据标注**即可；禁止因外部签认或正式结算价格尚待核实而关闭数学建模、多方案排序或资金-效益帕累托优化计算。
3. **硬边界在接口层，软忠实度靠结构化交付（Never Regex Whack-a-Mole on Prose）**：权限隔离、只读边界与强类型校验证据必须固化在工具接口与 Schema 层；禁止使用不断膨胀的中文词法/否定回溯正则拦截自然语言综合分析。
4. **先定义数学目标，再编写精简代码与单测（Math-First, Lean Implementation）**：规范条款引用必须建立在逐字原文锚点校验上；新增升级实验一律置于独立版本化目录（如 `knowledge_v4`、`prediction_v3`、`decision_v2`），绝不触碰历史已封存清单与数据。
