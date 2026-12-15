# 项目接续

## 当前状态速览（Agent 必读 · 截至 2026-12-14）

> 本节汇总运行基线、隔离研究（Phase 1–4 及 Phase A–E）、环境分工、受保护清单和待办事项。下方保留自 `2026-12-05` 起的接续记录。详见 [交接文档.md](交接文档.md) 与 [docs/progress.md](docs/progress.md)。

### 1. 分层版本对照（线上 / 登记基线 vs 隔离科研升级）

| 研究层级 | 线上 / 登记基线（8000 / 8771 服务使用） | 最新隔离科研升级（未替换线上服务） | 核心报告与主产物 |
|---|---|---|---|
| **知识与规范推理** | `knowledge_v3`（`3,128` 条款、`4,048` 分块、`26` 条已审核规则 `active_rules_v3.json`，S1 服务默认加载） | **Phase 1 · `knowledge_v4`**：27 条规则 + 44 条边逐字原文零失配；修复 `HIR_MATERIAL_COND` 误引；14,090 单元 × 6 工法 D-S 四区筛查（388 候选中 268 单元 ≥2 种 L1 备选，L2 双备选 0）；VoI 补测排序 | [knowledge_v4_report.md](results/research/knowledge_v4/knowledge_v4_report.md) · [evidential_screening_summary.json](results/research/knowledge_v4/evidential_screening_summary.json) |
| **路面性能预测** | `prediction_v2` + `markov_5yr_v2`（已丢弃广云 `654` 条异常 2025 观测；52,836 跃迁；14,090 运营单元；S1 服务挂接 `runtime_v2_bundle_2024.pkl`） | **Phase 2b · `prediction_v3`**：锁定 `ThreeState-K1+K2abcd`、`forward_nexcp_weighted`、`balanced`、`γ=0.7`；`2024→2025` 探索五项联合覆盖 `84.54%`、Full-5 边际 PCI `87.33%`、降级 PCI `69.55%`（`<90` 降级样本仅 `10/274`）；14,090 行运营预测 | [pred_v3_report.md](results/research/prediction_v3/pred_v3_report.md) · [operational_2025_v3.parquet](data/prediction_v3/operational_2025_v3.parquet) |
| **决策与项目组合** | 确定性工作流 **`H1→H4`**（登记链：`H1=f8b202fe88d975c1b9989609` → `H2=3589abc3c4096ac303594ea2` → `H3=2e799c11c7cdaab49317d590` → `H4=9ade9a628cb8d594f43b4e3d`；14,824 主网格 / 14,090 运营 / 654 隔离 / 80 水泥；388 预防候选、310 计价、78 专项待核） | **Phase 3 · `decision_v2`**：388 候选 SMAA-2（10,000 次抽样，种子 42）；310 计价单元 / 724 选项区间费用帕累托优化；**500 万元**拐点选中 173 单元覆盖 `34,996.62` 风险加权 m²（较贪心最优 `+7.55%`）；20 组 Bel 门槛不改最优值 | [decision_v2_report.md](results/research/decision_v2/decision_v2_report.md) · [smaa2_unit_rankings.csv](results/research/decision_v2/smaa2_unit_rankings.csv) |
| **Agent 与交互** | 本地对话工作室 `agent_client`（`8771` 端口，C1–C5 + C6 冻结研究 + V2/V2.1/V2.2 修订；15 基础 + 14 专业只读工具，挂接登记 H4；V2.2 内部新题 W 组 4/6、C6 回归 15/16） | **Phase 4 · `agent_v3`**：只读能力白名单 + 结构化十进制核验；253 轮离线回放拦截从历史 `122` / V2.2 复算 `102` 降至 `5` 轮（原拦截后放行 117 轮全过复核）；压力样例拦截 `24/24`、误拦 `0/12`；8 跨层集成场景通过 | [agent_v3_report.md](results/research/agent_v3/agent_v3_report.md) · [replay_ablation_turns.csv](results/research/agent_v3/replay_ablation_turns.csv) |

**Phase A · [knowledge_v4_1](results/research/knowledge_v4_1/knowledge_v4_1_report.md)** 在独立目录增加三层规范效力、检测包组合优化及两跳证据打包。14,090 个运营单元生成 [169,080 行矩阵](results/research/knowledge_v4_1/evidential_unit_matrix_v4_1.parquet)，开、闭上界候选分别为 388、389。开区间候选均有至少两种 L1 备选，当前达到两种 L2 核验的单元为 0。补测价格与通过率为情景假设。线上服务和既有决策版本继续使用原基线。

**Phase B · [`prediction_v3_1` 与 `markov_5yr_v2_1`](results/research/prediction_v3_1/pred_v3_1_report.md)** 仅用截至 2024 年的跃迁拟合，加入 GPD 尾部、分块核加权区间、Copula、跨路线门控和删失敏感性。五项联合覆盖 90.26%，PCI 联合宽度 6.913 分，留一路 5/7 胜持续性。[运营预测](data/prediction_v3_1/operational_2025_v3_1.parquet) · [五年包络](data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet) · [复现清单](results/research/prediction_v3_1/manifest.json)

2024→2025 探索性回放的首次等块反馈覆盖为 82.5823%，评分后按历史路网单元占比复算为 82.4376%。起报时已知的低分降级组覆盖从 13/38 升到 30/38，区间均宽从 8.79 增至 18.10 分。事后按次年实测低于 90 分筛选的降级组仅覆盖 33/274，须分别解释。2025 起报的 14,090 行保留旧版运营表的全部字段。河惠莞 3,038 个降级单元的历史路线模式支持为 0，按通用规则告警。五年中增长情景下 2030 年预警率为 6.32%–6.83%。下一步需新年度及真实外部路网独立验证，线上仍用原登记版本。

**Phase C · [decision_v3](results/research/decision_v3/decision_v3_report.md)** 只读衔接 Phase A 证据与检测包、Phase B 年度预测与五年包络。新增按工法计价的八年 LCCA、三组完整 SMAA-2 名次矩阵、安全优先与桥隧核验队列，以及变长单元连片施工优化。[六张工程台账](results/research/decision_v3/ledgers/) · [同预算对照](results/research/decision_v3/matched_baseline_duel.csv) · [等支出上限复算](results/research/decision_v3/matched_spend_audit.csv) · [复现清单](results/research/decision_v3/manifest.json)

500 万元允许连接情景为 129 个候选、21 个过渡单元、36 个施工段，路面支出 4,999,750 元。95 个安全复核单元中覆盖 47 个，其余 31 个转专项核验，17 个缺可行连续施工窗口。78 个专项单元均有独立核验安排。双模式 24 组无非豁免短段。与同档较优贪心相比，同预算 18 胜 6 平，收紧至贪心实际支出后 2 胜 22 平，展示档两种口径都持平。进场、恢复、施工长度和专项费按情景试算，微表处采用超级微表代理价。跨网试验仅用合成数据。H1–H4、8000 与 8771 继续使用原登记版本。

**Phase D · [只读养护研究台](http://127.0.0.1:8780/research_v2/)** 由 [research_v3_ui](src/pavement_knowledge/research_v3_ui/) 与 [app/research_v2](app/research_v2/) 独立提供。按车道、米桩与单元 ID 连接 A 的工法证据、B 的年度分位点与五年包络、C 的 SMAA-2 排序和连片投资组合。预算限于当前约束已有的可行解，路线限额情景中的 R 编号按入选清单重建。六张台账固定于 Phase C 归档方案。唯一 POST 仅做单元补测假设的内存推演。原始观测、预测和反事实结果分别展示，无对话或外部模型调用。

[验收报告](results/research/ui_audit_v3/ui_audit_v3_report.md) · [对比度审计](results/research/ui_audit_v3/wcag_contrast_audit.json) · [零漂移与测试清单](results/research/ui_audit_v3/manifest.json) · [复核用例](tests/research_v3_ui/)。外部目录已用三条合成路线验证。原生浏览器视口与读屏器、真实外部路网仍待复验。8000、8771 与所有已登记的上游产物保持原状。

**Phase E · [论文评价与双高工盲评](results/research/thesis_evaluation_v3/thesis_evaluation_v3_report.md)** 汇总第 3–5 章九项实验，按整题做配对置换，按路线与起点公里块做配对自助抽样。可从[消融总表](results/research/thesis_evaluation_v3/ablation_master_summary.csv)、[统计检验](results/research/thesis_evaluation_v3/statistical_tests.json)、[严格等支出解](results/research/thesis_evaluation_v3/strict_equal_spend_certificates.csv)、[六张论文图](results/research/thesis_evaluation_v3/figures/)与[复现清单](results/research/thesis_evaluation_v3/manifest.json)回查。全程离线，无对话评价。未暴露题集有 21 题，19 题计分，61 为必需证据组数。对旧版 1,059 对排除记录，670 对改为建议偏离，1 对改为预处治。缺 PSSI 的就地热再生误核验标志由 313 个降为 0。

全样本零概率漏报 243→0，仍有风险低估。已知低分回退组的覆盖改善伴随均宽增加。原归档缺少独立边际对照，重放三种已封存抽样且哈希一致后补算，Gaussian 与独立边际的 PQI CRPS 差值区间跨零。留一路微平均 MAE 从 1.53943 降到 1.46454，移除广云测试行后差值区间跨零。跨路线提升集中，不能归因于缺乏有效训练变异的 K2d。Phase C 的贪心账单上限允许节余，Phase E 严格固定实际总费后对较优贪心为 0 胜 24 平。

[四层迁移审计](results/research/thesis_evaluation_v3/generalizability_master_audit.json)用 4 条新合成路线、3 类等级、144 个变长单元及独立供体，逐项复核 288 个工法证据对、预测、连片方案和 6 张台账的接口回显。合成验证覆盖计算和数据衔接，尚无独立外部精度结论。双轨工作簿为未评分母版，协调人只发放规程和工作簿副本。轨 A 使用真实单元底稿与明示的遮蔽、结构和项目阶段题设。轨 B 保留两个历史版本的不同计费口径。

**Agent V4 · Wave 2（F5–F6）** 已将 [11 个 A1–A5 工具](results/research/agent_v4/tool_capability_matrix.csv)接入独立 [LangGraph 编排器](src/pavement_knowledge/agent_v4/orchestrator.py)。在仓库根运行 `environments/agent/.venv/bin/python -B scripts/agent_v4/cli_chat.py --project road_kg_default`，可用 `--session` 续接。工作台与 CLI 默认即启用 AI（DeepSeek）模式，共用独立交互账本。Wave 2 测试使用临时会话与模拟 HTTP，未改动 8000、8771 或 8780 入口。

广云七轮演练在临时项目中生成 [plan_v3 年度建议与六张台账](results/research/agent_v4/wave2_guangyun/road_kg_default/plan_v3/annual_report.html)。预算单独变更时复用上游计算，工法集合或权重变化时重算 SMAA、LCCA 与连片优化。示例版本号仅在该演练工作区内有效。详见[命令与验收记录](docs/progress.md#2026-12-14-agent-v4-wave-2)。

**Agent V4 · Wave 4（F8）** 已对独立工作台和编排器完成[离线评测](results/research/agent_v4/agent_v4_report.md)。84 道单轮题和 20 个多轮场景合计 155 轮。B3 完成 94/104，B2 完成 68/104，配对差为 +25.0 个百分点，95% 区间 [+17.3, +33.7]。B0、B1 仅比较 9、21 道原生工具题。七项验收和九项内部及合成路网实验均通过，真实跨省数据与独立工程师盲评仍待验证。保留案例检索、五年情景及受限工法等未完成题。详见[执行记录](docs/progress.md#2026-12-14-agent-v4-wave-4)。

**Phase F · [Gate 3 整改](results/research/agent_v4/cross_review/round3_final_review.md)** 已修复 7 项 P1 和 4 项 P2，四个 Wave 共 116 项测试通过。既有 [F8 Live 批次](results/research/agent_v4/evaluation/summary_metrics.json)已完成 44 题、68 轮，同题 Live 23/44、离线 41/44。其中模型成稿 7 轮、请求后回退 56 轮、纯本地 5 轮。本次仅从原评测重建图文，未重新评分或发起真实调用。F8 的 141 条 SQLite 记录与 Live JSONL 逐字段一致。

V4 总上限 500 次，`databases/agent_v4/llm_usage_v4.sqlite3` 为 F8 专用，累计上限 240 次。工作台与 CLI 共用同目录 `interactive_llm_usage_v4.sqlite3`，累计上限 260 次。不得删除、重置或跨用途复用。已发布 Live 结果的目录拒绝 `--offline-full`，新离线批次须另选 `--out <新目录>`，原目录可单独使用 `--rebuild-report`。详见[命令与核验](docs/progress.md#2026-12-14-agent-v4-gate-3)。

**Agent V4 · 对话与预测展示修订（2026-12-14）**　[8781 工作台](http://127.0.0.1:8781/agent_v4/)默认进入决策对话，按需切换研究工作台。身份询问直接读取当前运行配置。无回执问答与工程分析分别成稿，前端标明本地回退。单元次年中位数和五年马尔可夫期望值分开展示，保留归档回升。见[复现和核验记录](docs/progress.md#2026-12-14-agent-v4-对话与预测展示修订)。未重训、重评或增加外部调用。

**隔离科研版 `prediction_v3_2` 与 Agent V4 预览接入（2026-12-14）**　已完成独立 [研究与验收报告](results/research/prediction_v3_2/pred_v3_2_report.md)、53 份隔离数据/图表/审计产物、281,800 行 2025 起报四情景五年预测（654 行广云异常仍保持隔离，14,090 单元仅针对标准 PCI），及 Agent V4 隔离工作台与 `/forecast_v3_2` 只读端点接入。将自然潜态衰减（零上升两阶段 hurdle + 离散正损失）、显式养护情景（严格同车道工程簇 64 项 / 596 单元，`TRT_NOVACHIP` 0 严格 / 13 混合回填不虚构恢复率）与检测波动观测层（$\sigma_e=2.3187$ 分）解耦。**诚实结论：当前尚不具备替换线上模型证据**（2024→2025 11,052 端点主臂 MAE `1.9952` 高于持续性 `1.5124` 与原年度 `1.6220`，起报 `<90` 覆盖 `68.80%`）。已完成独立 `codex_review` 全部 4 P1 + 15 P2 整改、离线 8 案例验收、`163 passed in 75.23s` 联合回归与 `1440×900` / `390×844` 界面实测（零 LLM 调用，9 份保护清单与未暴露清单零漂移，未替换线上服务）。详见[进度记录](docs/progress.md#2026-12-14-prediction_v3_2-潜态预测与-agent-v4-隔离接入)。

### 2. 环境分工与速查入口

- **根 `.venv`（对应冻结 [uv.lock](uv.lock)）**：运行知识服务、v1/v2 预测与 `8000` 统一 S1 服务（`.venv/bin/python scripts/knowledge_service.py serve`，启动后确认 `GET /api/v2/health` 返回 `decision_contract="s1"` 与 `status="ok"`）。
- **`environments/agent/.venv`（对应 [environments/agent/pyproject.toml](environments/agent/pyproject.toml)）**：运行 `H0–H4`、对话工作室 `8771`（`environments/agent/.venv/bin/python -B scripts/maintenance_client.py`，纯本地工具可加 `--local-only`）及 Phase 1–4、Phase A–E 的隔离流水线与联合测试。
- **Phase D 独立入口**使用同一隔离环境。在仓库根运行 `environments/agent/.venv/bin/python -B scripts/research_v3_workbench.py`，默认监听 `127.0.0.1:8780`。健康检查为 `GET /api/v3_research/health`，路网元数据为 `GET /api/v3_research/network_meta`。可用 `--data-root` 装载外部同构目录，用 `--config` 覆盖[路径和展示参数](configs/research_v3_ui/workbench.yaml)。
- **Phase E 离线入口**为 [run_thesis_evaluation_v3.py](scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py)。`--verify-only` 只查摘要、依赖和空表，`--verify-replay` 在独立临时目录双重构建并核对现有交付，拒绝覆盖不同版本。环境与命令见[验收记录](docs/progress.md#2026-12-14-phase-e--thesis-evaluation-v3)。
- **Phase F（Agent V4）独立服务与交互入口**使用 `environments/agent/.venv`：工作台默认即 AI（DeepSeek）模式，启动命令 `environments/agent/.venv/bin/python -B scripts/agent_v4/run_agent_v4_server.py`（监听 `127.0.0.1:8781/agent_v4/`，健康检查 `GET /api/v4/health`，使用隔离账本 `databases/agent_v4/interactive_llm_usage_v4.sqlite3`）；命令行终端 `environments/agent/.venv/bin/python -B scripts/agent_v4/cli_chat.py --project road_kg_default`（默认即 AI 模式，支持 `--session` 续接）。
- **`.venv-embedding`**：常驻 Apple Silicon MPS `bge-m3` / `bge-reranker-v2-m3` 服务。
- **测试规范**：执行 `pytest` 统一加 `--basetemp=/private/tmp/...` 与 `-W error::FutureWarning`；宿主机若已占用 `databases/p7_index/qdrant/.lock`，禁止强杀宿主机进程，应复制索引至临时目录并通过 `PK_RETRIEVAL_INDEX_DIR` 隔离运行旧检索测试。

### 3. 不可破坏边界与隔离规则

1. **受保护清单零漂移**：[manifest_guard.py](src/pavement_knowledge/audits/manifest_guard.py) 校验的 **9 份核心清单（830 项）** 与 [data/benchmark/knowledge_v3_unexposed/manifest.json](data/benchmark/knowledge_v3_unexposed/manifest.json)（锁定 `app/index.html`、`databases/pavement_knowledge.duckdb`、空白人类盲审模板）以及 `Phase 2b / 3 / 4 / A / B / C / D / E`、`C6` 清单须始终保持 `drift=[]`。
2. **只读权威源与质量标注**：`databases/pavement_knowledge.duckdb` 只读打开；`data/raw/`、`data/standard/` 严禁修改；广云 G80 `654` 条异常 2025 观测按清单隔离；模型输出均带 `knowledge_kind = "model_prediction"`、`advisory_only = True`，参考单价与研究排序不替代结算价或行政批复。
3. **外部 LLM 账本隔离**：评价账本（500 次上限已用 453 次结束）与客户端联调账本（[trial_20261213.sqlite3](databases/agent_client/trial_20261213.sqlite3)，20/20 已满）均禁止重置或跨用途复用；严禁外发原始表格与规范全文。

### 4. 当前待办与人工阻塞项

- **Phase E 独立验证**待两位道路养护高级工程师分开评阅 60 对规范及补测题和 14 对施工排程，另需新年度及外部真实路网。回收后单独冻结副本，未经授权不得查看映射或分析实表。
- **Phase D 验收**已通过 28 项专项与 414 项联合回归。全仓 1,525 项通过、4 项既有失败、0 个 FutureWarning。P0/P4 资料版本差异、P11 基准旧路径和 MPS 设备访问仍待解决，详见[实施与复核记录](docs/progress.md#2026-12-14--phase-d-只读养护研究台)。
- **Phase 1–4 论文总结与独立评阅交付**：`agent_v3` 45 题专家盲评包（`reviewer_A_packet.csv` / `reviewer_B_packet.csv`）已就绪，密钥留存于 `results/research/agent_v3/human_blind_review/sealed_key/`，当前状态 `awaiting_independent_human_engineers`。
- **四套待独立人类工程师盲评材料（空白栏严禁 AI 填写）**：[knowledge_v3_unexposed/human_blind_review](data/benchmark/knowledge_v3_unexposed/human_blind_review/)、[agent_client_review/20261213](results/research/agent_client_review/20261213/)、[agent_v3/human_blind_review](results/research/agent_v3/human_blind_review/)、[Phase E 双轨评审规程](results/research/thesis_evaluation_v3/blind_pack/expert_blind_review_protocol.md)。
- **工程数据与核签缺口**：H1–H4 独立 SQLite 仍余 `32 / 53 / 47 / 28` 张待审票据；2026 年实际批复与执行、项目级弯沉/最大车辙深度/芯样厚度、同基期结算量价、可用资金与施工条件待核实；广云 G80 654 条 2020/2025 原表同值需线下归档复核。

---

## 历史阶段接续流水（2026-12-05 — 2026-12-14）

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

## 2026-12-11 路网级五年衰减预测扩展（方法二：协变量驱动非齐次马尔可夫链）

在不触碰任何既有预测代码、数据库及 8 份封存清单的前提下，新增并验证面向五年养护规划的**协变量驱动非齐次马尔可夫链**（[markov_5yr_v1.yaml](configs/prediction/markov_5yr_v1.yaml) · [markov_chain.py](src/pavement_knowledge/prediction/models/markov_chain.py) · [run_markov_five_year.py](scripts/prediction/run_markov_five_year.py) · [test_markov_five_year.py](tests/prediction/test_markov_five_year.py)），并通过 `review-astra` 跨模型只读审查八项强化后完整重跑：

- **三组实验与短长衔接**：① 时间滚动外推（`A1` 1–4 年 / `A2` 1–3 年 / `A3` 1–2 年，拟合按起报年截断养护证据）中，`A3` 引入 `Tobit` 删失高斯混合锚定（保留 `PCI=100` 点质量 `S0`）使 `PQI` 与 `SRI` 第 2 年 RPS 降至 `0.0507` 与 `0.0997`；② 七路留一 5 年盲测（`6` 路 `h=5` `4,568` 条 PCI / `4,388` 条 PQI·SRI + `S6` `h=4` `3,038` 条）中，**`MC-3-CalibratedGBDT` 取得最低 5 年 `PCI` RPS = `0.0831`（MAE `2.9539`）与最低 `PQI` RPS = `0.0726`（MAE `1.0516`）**，显著优于 `MC-0`（`0.1325 / 0.0957`）与线性外推 `MC-2`（`0.1911 / 0.1368`）；③ `2026–2030` 全网规划推演（`14,744` 单元）输出 0%/3%/5% 重车增长情景下路网等级与预警里程（3% 情景 2030 年 `MC-2`/`MC-3` PCI 预警里程 `392.2 / 357.7` 车道公里）及 4 幅 600 DPI 图件，全部标记 `knowledge_kind = "model_prediction"`。
- **验收**：`test_markov_five_year.py` 等 6 个预测与基线保存测试文件共 **113 项**全部通过（`-W error::FutureWarning`），全部 8 份受保护封存清单均为 `drift=[]`（[markov_5yr_report.md](results/research/performance_prediction/markov_5yr_planning/markov_5yr_report.md) · [manifest.json](results/research/performance_prediction/markov_5yr_planning/manifest.json)）。

## 2026-12-12 第 1 批整改（F0 只读审计与结论校准完成）

完成零漂移 F0 事后只读审计（[f0_audit_report.md](results/research/design_audit_f0/f0_audit_report.md) · [summary.json](results/research/design_audit_f0/summary.json) · [manifest_guard.py](src/pavement_knowledge/audits/manifest_guard.py)）：确认广云 G80 2020/2025 原表存在 `654` 个非满分同值及 `640` 个病害向量完全相同单元（剔除后 `M3` 与 `Persistence` 的 MAE 排名反转）；一年 `M3 vs Persistence` `ΔMAE` 在 1/5/10 km 块尺度的 CI 均跨零（`ΔRMSE` 显著）；五年实验 B 补算 `Persistence` 后其微平均 PCI RPS（`0.0678`）优于 `MC-3`（`0.0831`），但 `PQI/SRI` 与 PCI 路线宏平均仍由 `MC-3` 占优；五年队列 `PCI < 90` 留存率仅 `13.32%`（IPCW 后预警率升至 `9.97%` / 截断 `8.64%`）；`Hybrid` 降级车道点预测预警仅命中 `1/452`、`Full-5` 联合覆盖率为 `42.22%`。13 项专项与基线测试通过，9 份保护清单全部 `drift=[]`。

## 2026-12-12 第 2 批整改（知识层 `knowledge_v3` 核心修复完成）

在不改动任何冻结文件的前提下构建隔离包 [knowledge_v3](src/pavement_knowledge/knowledge_v3/)，并经 `review-astra` 审查修复全部 9 项 P1 缺陷：① `normative_snapshot_v3` 从 8 份规范构建 `3,128` 条款 / `4,048` 分块 / `3,128` 图节点（共享 ID 内容 SHA-256 100% 一致）；② `active_rules_v3.json` 统一编译 `21` 条既有规则与 `5` 条已签核 WP1 规则（含适用域与跨阶段消歧），静态关系分离 `HAS_DIFFERENT_THRESHOLD` 与查询期 `CONFLICTS_WITH`；③ 修复 `TemporalContext` 年度截断与检测行内未来养护回填泄漏、保留多段车道与原表区间/方向冲突提示、接入 `OfflineEvaluatorV3` 与四层指标数值绑定引用拦截。`94` 项测试通过（`-W error::FutureWarning`），9 份保护清单全部 `drift=[]`。

## 2026-12-12 第 3 批整改（Batch 3A 知识层消融与 Batch 3B 预测层 v2 完成）

- **Batch 3A（知识层独立验证）**：构建 `21` 题零暴露基准 [knowledge_v3_unexposed](data/benchmark/knowledge_v3_unexposed/)（与既有路段/1km 块/来源重叠度全部为 0）与空白双工程师盲审模板；G0→G3 零暴露必需证据组召回率由 `47.92%` 升至 `82.29%`、完整通过率由 `0%` 升至 `75.00%`；纯增量对比证实 6,000 字符上限导致 `-7` 组净负增益（丢失 16 组），D1 案例漏斗实证 `1,730` 条 B 级/`0` 条 A 级案例在严格时间截止下的稀缺性（P13 可用 `7/50`、留出可排序 `0/6`）。
- **Batch 3B（预测层 [prediction_v2](src/pavement_knowledge/prediction_v2/) 与复审整改）**：按实测上行 `A/C/E`、下行 `B/D/F` 拓扑重建 `68,270` 年度观测与 `53,490` 跃迁（逐行对齐 v1）；经 `review-astra` 审查修复跨校准分区邻居泄漏（重合 `0`）、`pci_fallback` 禁用 PQI 风险（`unavailable_pci_only`）、混合结构单元不参与聚合（`6,946` 条）、P6 子案例最晚后测年截断、MPS/CPU 四组分层探针（最大差 `2.86e-06`）与面板脚本不覆盖运营文件等 6 项问题。`TwoStage+K1+K2abcd` 降低 RMSE（`2.6966` vs 持续性 `3.1543`）但 MAE（`1.7132` vs `1.6906`）与 LORO 仍未超过持续性；`Full-5` 联合共形覆盖率达 `85.23%`（低 PCI 子集 `81.63%`），`pci_fallback` 预警命中 `28/452`。`121` 项测试通过（`-W error::FutureWarning`），9 份保护清单 `drift=[]`。

## 2026-12-12 第 4 批整改（Batch 4 Markov v2、区间规范预筛与统一 API/UI v2 完成）

- **Markov v2 与双路径五年规划（[markov_v2.py](src/pavement_knowledge/prediction_v2/markov_v2.py)、[markov_5yr_v2_report.md](results/research/markov_5yr_v2/markov_5yr_v2_report.md)）**：强制全表纳入 `Persistence` 基线、并列 unweighted 与 `IPCW / IPCW-p99` 留存口径；`InflatedOrdinalAnchor` 将 2024 `full_5` 首年实测 TVD 由高斯 `0.4620` 降至 `0.0418`（MAE `2.2229 -> 1.2894`）；五年空间回顾中微平均 PCI 预警高估由 `MC-3` `9.85%` 降至 `SoftConstrainedMarkov` `5.72%`，但严格因果截断（`2021→2025`）仍显示 1 年训练数据下第 4 年预警率 `13.27%` vs 实测 `6.57%`，`Persistence` 仍占优势；`Full-5` 64 条轨迹合成 JTG 5210—2018 PQI，`pci_fallback` 仅输出风险界（2026–2030 共 `1,179,520` 条）。
- **区间感知规则预筛与 Service/API/UI v2**：[interval_rules.py](src/pavement_knowledge/prediction_v2/interval_rules.py)（4 层 `TypedRuleInput`、26 条已审核规则 5 态判定与独立 `recommendation_status`）、[service_v2.py](src/pavement_knowledge/prediction_v2/service_v2.py)（修复 `model_age_years`、分页上限标 `not_evaluated`、分离 `raw_p10/p90` 与 `conformal_lo/hi`、过滤零权重 K2、`cutoff_maintenance_flag` 支持域、DuckDB 只读离线运行）、[api_v2.py](src/pavement_knowledge/prediction_v2/api_v2.py)（`create_v2_unified_app` 保留 v1 路由并挂载 `/api/v2/*` 与缺失制品 503 处理）及非破坏性增量面板 [prediction_v2_panel.js](app/prediction_v2_panel.js)（通过 `app/prediction_view.js` 挂载，`app/index.html` 保持未改）。
- **验收与遗留人工项**：经 `review-astra` 审查修复全部 5 P1 + 4 P2 缺陷后，v2/audit/baseline `147 passed` + 隔离 Qdrant 索引副本下 `tests/prediction` `152 passed`（合计 `299 passed, 0 failed`，宿主机原有 PID `19999` 持有 `databases/p7_index/qdrant/.lock` 未改动），9 份保护清单 `drift=[]`。仅剩两项需人工完成：双工程师盲审填写 [human_blind_review](data/benchmark/knowledge_v3_unexposed/human_blind_review/) 及广云 G80 2020/2025 原始 Excel 同值溯源。

## 2026-12-12 追加整改：双模型独立盲审与广云 G80 异常 2025 年段丢弃

- **双模型独立只读盲审（[dual_model_blind_review_report.md](results/research/knowledge_v3/dual_model_blind_review/dual_model_blind_review_report.md)）**：`Antigravity Neon High` 与 `Codex GPT-6.3-Astra xhigh` 在白名单只读隔离下分别独立完成 21 题零暴露基准盲审并运行官方 `cohen_kappa_scorer.py`：`rating` 与 `evidence_rating` 均取得 `n=21, agreement_rate=1.0, cohen_kappa=null`（21/21 全部判 `1`，依协议期望一致率为 1 时 κ 未定义）。原始人类空白模板 [human_blind_review](data/benchmark/knowledge_v3_unexposed/human_blind_review/) 保持零修改（`UNEXPOSED_DRIFT=[]`）；本结果明确界定为 Dual-LLM 独立盲审（不替代人类执业签审）。
- **广云 G80 非满分同值 2025 年观测丢弃与复审整改**：从 `panel_v2`、`operational_2025_v2`、P6 先验池（排除 17 个含异常后测的父案例）与 `markov_v2` 全流程丢弃广云 `654` 条 `PCI_2020 == PCI_2025 < 100` 的 `2025` 年观测，保留 `2020—2024` 有效历史；清洗后跃迁 `52,836`（`2024→2025` `11,052`）、运营快照 `14,090`、五年规划 `1,127,200` 条。经 `review-astra` 审查并修复 P1（在清洗后 v2 上重拟合 30 次 `MC-3`、`mc3_fit_support.csv` 确认剔除 635 条异常 PCI）与 P2（固定起点 `6,594` / `518` 将被丢弃终点视作删失，五年留存 `4,420/6,594 = 67.03%`、`36/518 = 6.95%`）。全量校验：`152`（v2/audit/baseline）+ `152`（隔离索引 `tests/prediction`）= **304 passed, 0 failed**（`-W error::FutureWarning`），9 份受保护清单 `drift=[]`。

## 2026-12-12 Agent 编排前置整改完成

后续工具使用 [统一决策服务入口](src/pavement_knowledge/prediction_v2/decision_api.py)，以 `.venv/bin/python scripts/knowledge_service.py serve` 启动，确认 `/api/v2/health` 返回 `decision_contract=s1` 和 `status=ok`。原 v1 与旧 v2 工厂仅用于历史对照。独立预筛改为按单元和年份回读归档预测，详见 [接口文档](docs/api_documentation.md#agent-编排前置接口s1)。

五项联合区间已用于预测规则预筛。广云异常按 2025 年隔离，涉及 654 个单元、19 个子案例和 17 个父案例。严格历史模式无入档凭据时禁止预测。降级单元仅作 PCI 趋势参考，保留复测提示。14,090 个运营单元通过[全量核验](results/research/decision_preconditions/verification.json)，317 个分组测试通过，9 份保护清单无漂移。未开始 Agent 编排，未调整模型。详见[进度及限制](docs/progress.md#2026-12-12-agent-编排前置整改验收)。

## 2026-12-12 路网养护决策 Agent 编排设计

[编排方案 v0.1](docs/agent_orchestration.md) 按 JTG/T 5310—2026 设计日常养护与预防养护两条路径，分开管理工程需求、规划入库和年度入选。当前只完成方案和数据可用性核对，未实施决策系统。后续建议先做路网底册、S1 接入和检测时效校验。现有 2025 年末快照可供情景研究，不能代替最新检测和当地计价、资源及处治效果依据。

## 2026-12-12 LLM 自适应编排提案

[v0.2 设计](docs/agent_adaptive_workflow.md)保留 v0.1 的规范程序和四个专业分工，提出按待决问题动态取证和比较替代方案。已核对云罗两类缺项模式。后续用确定性分组和固定取证顺序作对照，尚未实施或验证动态编排的增益。

## 2026-12-12 多规范编排方案

最新设计入口为 [v0.3 多规范编排方案](docs/agent_multistandard_workflow.md)。按广东高速路段目标组织需求、分阶段取证、检查与日常任务、预防工程、分项费用和年度建议。JTG/T 5410—2026 表 4.3.3-1 高速公路 PCI 表注与表体的对应关系待专业确认。该方案未启用新规则，未实施编排或生成正式计划。

## 2026-12-12 LangGraph 与 Harness 设计

[v0.4 运行设计](docs/agent_harness_design.md)沿用 v0.3 的业务依据。LangGraph 管理状态、分流、补证和复核，LangChain Core 连接模型与受控工具。文档目录内的[只读样例](docs/agent_harness/verify_design.py)已用真实 S1 与模拟模型核对 10 个场景。没有接入真实模型、生产路由、持久化或写库。后续先解决现有环境与 uv.lock 中 LangGraph 等依赖不一致的问题，再开展 H0 运行基础、H1 底册与证据复核。[验收方案](docs/agent_harness/acceptance.md)区分控制检查与待实施的业务、模型对照试验。

## 2026-12-12 H0 养护 Agent 运行基础完成

[H0 验收与复现](docs/agent_h0.md) · [运行器](src/pavement_knowledge/agent/runtime.py) · [执行记录](docs/progress.md#2026-12-12-h0-养护-agent-运行基础)。四份实验清单固定了根 `uv.lock`，Agent 使用 `uv sync --project environments/agent --python 3.12 --locked --extra prediction` 和 `environments/agent/.venv/bin/python`。基础环境可省略预测依赖。已验证受控只读动作、越权拦截、复核过期、跨进程恢复、并发重放与 S1 健康状态。68 项 H0 测试与 162 项既有回归均通过，9 份保护清单零漂移。

当前仅支持可信宿主下的本地只读工具。回执保存前异常退出可能重读，确认缺项不放行工法。未连接实际 LLM、未上线业务审批。下一阶段 H1 为 A1 底册与 A2 证据复核、同类问题合并、待办和来源回查，尚未启动。

## 2026-12-12 H1 路网底册与证据复核完成

[H1 使用说明](docs/agent_h1.md) · [本轮报告](results/research/agent_h1/f8b202fe88d975c1b9989609/report.md) · [执行记录](docs/progress.md#2026-12-12-h1-只读取证与全网对账)。使用 `environments/agent/.venv/bin/python -B scripts/agent_h1.py`。本机运行 `f8b202fe88d975c1b9989609` 按 2025 年末运营快照对账 14,824 个主网格单元，逐行复核 14,090 个运营单元，隔离 654 个，水泥路面另列 80 个，8 个历史变体不重复计量。固定 82 组与归并 32 组展开后保留相同的 34,426 条对象与问题关联。32 张本机票据仍待人工复核，确认缺项不等于解除限制。

308 项测试通过，9 份实验保护清单零漂移。全网走确定性路径，受控模型使用测试替身。应评范围、精确检测与入档时间、分项覆盖、结构与历史冲突仍待核实。尚未启动 H2 的技术状况判定、病害诊断与养护需求分析。

## 2026-12-12 H2 技术状况、病害与养护需求

[H2 使用说明](docs/agent_h2.md) · [本轮报告](results/research/agent_h2/3589abc3c4096ac303594ea2/report.md) · [工程师复核](results/research/agent_h2/3589abc3c4096ac303594ea2/review.csv) · [执行记录](docs/progress.md#2026-12-12-h2-路面技术状况与养护需求分析)。在 H1 版本 `f8b202fe88d975c1b9989609` 上运行 `environments/agent/.venv/bin/python -B scripts/agent_h2.py`，得到 `3589abc3c4096ac303594ea2`。14,090 个运营单元中 1,086 个有正值病害，147 个需要优先核对安全现况。388 个命中预防需求参考表，264 个兼有修复核查线索。实测与预测分列，5,456 个降级单元无预测工法结论。已核对 363 项测试，9 份保护清单零漂移。

53 组 H2 复核仍待人工处理，独立库为 `databases/agent/h2.sqlite3`。未知条件无自动放行。优先核实当前巡查记录、检测日期、分项覆盖、已批地方阈值、工程完工及结构证据，工程师复核需求、反例和设计表注。尚未运行真实 LLM 策略实验。未进入 H3 投资与排序或 H4 计划与展示。

## 2026-12-12 H3 养护投资与项目组合

[H3 说明及试算命令](docs/agent_h3.md) · [全网报告](results/research/agent_h3/2e799c11c7cdaab49317d590/report.md) · [复核单](results/research/agent_h3/2e799c11c7cdaab49317d590/review.csv) · [执行记录](docs/progress.md#2026-12-12-h3-养护投资与项目组合)。H2 运行 `3589abc3c4096ac303594ea2` 经 `environments/agent/.venv/bin/python -B scripts/agent_h3.py build --h2-run 3589abc3c4096ac303594ea2` 得到 `2e799c11c7cdaab49317d590`。复跑编号一致。388 个单元级草案对应 1,269 个互斥工法备选。310 个单元能做普通路段的条件量价试算，724 条主体费用区间。207 个有三种同范围报价。78 个跨界或桥隧单元保留待核。参考价、实测、预测风险、规范算例和合成情景分列。

`databases/agent/h3.sqlite3` 中 47 组待审。签收不批准工法、工程量、预算或权重。正式项目名次、收益与年度可行性仍缺依据。联合 452 项测试通过，核验 9 份冻结清单 830 项零漂移。未改 H1/H2 票据和根锁文件，未启用真实外部 LLM。等待补证和后续阶段授权，尚未启动 H4 动态项目库、年度计划和可视化。

## 2026-12-12 H4 动态项目库与年度养护建议

[操作说明与规范](docs/agent_h4.md) · [工作台](results/research/agent_h4/9ade9a628cb8d594f43b4e3d/workbench.html) · [全网报告](results/research/agent_h4/9ade9a628cb8d594f43b4e3d/report.md) · [待审材料](results/research/agent_h4/9ade9a628cb8d594f43b4e3d/materials.csv) · [情景对照](results/research/agent_h4_scenarios/9ade9a628cb8d594f43b4e3d/README.md) · [执行记录](docs/progress.md#2026-12-12-h4-动态项目库与年度养护建议)。H3 `2e799c11c7cdaab49317d590` 经 `environments/agent/.venv/bin/python -B scripts/agent_h4.py build --h3-run 2e799c11c7cdaab49317d590` 构建 H4 `9ade9a628cb8d594f43b4e3d`。情景日 2026-12-12，事实截止 2025-12-31，按下一完整年度编制 2027 建议、2027～2031 滚动草案。2031 无预测，须更新数据和政策依据。

7 路段、14,824 主网格。147 个安全线索单元优先复查，2,856 个日历窗口加 1,215 条维修复查，388 个预防候选，核验列入与确认暂缓均为 0，金额未知。28 组材料均待审，`databases/agent/h4.sqlite3` 保存复核进度，`databases/agent/h4_versions/` 仅有真实初版。隔离测试的调整、回执和五组假设试排不得视为批准计划。使用 `status/verify/history/inspect --run 9ade9a628cb8d594f43b4e3d` 复查，真实补证再经 `revise` 或 `roll` 更新。533 项联合测试通过，9 份保护清单 830 项零漂移。未签发、派工、报送或使用真实外部 LLM。

H0～H4 已完成本地研究实现。业务使用前需核实 2026 年批复和执行、最新外部评定、分项覆盖、地方阈值和技术签认，补同基期量价、可用资金及施工、交通、环保条件。仍需独立工程师复核与模型策略评价，未授权自动审批或生产部署。

## 2026-12-13 Agent 系统综合联调与智能性评价

[评价说明](docs/agent_evaluation.md) · [结果报告](results/research/agent_evaluation/20261212/report.md) · [运行记录](docs/progress.md#2026-12-13-agent-系统综合联调与智能性评价) · [冻结配置](results/research/agent_evaluation/20261212/protocol.json)

H4 初版 `9ade9a628cb8d594f43b4e3d` 为本轮基准。两次完整临时重建通过，H1～H4 原库仍有 32、53、47、28 张待审票据。真实全网仍走确定性路径。已用 DeepSeek 做四个动作接口联调、24 道脱敏或合成调查题的组间对照、8 道合成开放题的两次回答。本轮授权上限 500 次，含连通性测试共用 453 次，已结束。后续复核执行 `environments/agent/.venv/bin/python -B scripts/agent_evaluation.py run`，从本机账本只读重放，再执行 `analyze` 与 `verify`。避免再次联网或将剩余调用量用于其他任务。原文和凭据不外发。

B3 自适应 28/48，B2 固定顺序模型 24/48，按来源聚类的差值区间跨零。B3 正确转办较多但对可交付情景更容易过度暂停。专用规则分支 24/24 只适用于这组可枚举开发条件。继续由程序控制准入、前置、资金和生效，模型用于有限补查建议与解释。计分和开放题核查均非独立工程师评审。582 项联合测试通过，保护清单 830 项零漂移，248 条轨迹和 496 份回执已离线重放。后续需独立标注与新留出组。真实工程资料不足事项沿用 H4，未授权生产审批、派工或报送。

## 2026-12-13 养护决策对话客户端

用户将目标明确为面向道路养护业务的通用对话助手。优先从[本机决策工作室](http://127.0.0.1:8771/)自由提出目标、在执行过程中核对证据、继续追问和改稿。H0～H4 保留为受控工具及冻结资料来源。启动方式、样例和边界见 [使用说明](docs/maintenance_client.md) 及[联调进度](docs/progress.md#2026-12-13-本地养护决策对话工作室)。

前后端分别位于 `app/maintenance`、`src/pavement_knowledge/agent_client`。运行 `environments/agent/.venv/bin/python -B scripts/maintenance_client.py`，或在 macOS 使用 `scripts/start_maintenance_client.command`。客户端仅查登记研究草案和假设情景，不写回 H1～H4。用户仅授权本次客户端脱敏联调 20 次 DeepSeek 请求，交付时共计 12 次，后续以 `databases/agent_client/trial_20261213.sqlite3` 为准，禁止重置额度或复用前一轮评价授权。原表、精确位置、量价及原文仅本地查阅。暂不能把开发对话当作独立工程判断能力评价。

## 2026-12-13 通用养护 Agent 详细设计

[下一版架构](docs/maintenance_agent_architecture.md)与[开源选型依据](docs/agent_harness_reuse.md)已整理。建议由一个主 Agent 持续跟进用户目标，按需调用 A1～A4，按交付内容核验规范、证据与权限。先验证重启后能追问原表、换统计口径能重算，再逐步引入情景分支和补测回流。当前仅完成设计与合成组件验证，运行中的客户端、H0～H4、依赖和模型授权均未变更。

## 2026-12-13 对话客户端 C1～C6 实施设计

续接[技术方案总览](docs/agent_client_plan/README.md)、[验收用例](docs/agent_client_plan/acceptance.md)及[基线复核](docs/agent_client_plan/baseline.md)。目前均为设计，尚未实施。C1 连续会话，C2 证据和主张，C3 自主编排，C4 情景回流，C5 专业协作，C6 独立评价。第一条拟验收路径是重启服务后还能追问原表第二行，改变排序后仍能回原行。现有校验器有比较关系写反仍放过的反例。既有 330 项选定回归通过，不能替代新版 54 条开发验收或新留出评测。旧远程额度不延用。

## 2026-12-13 客户端 C1

已完成[连续对话与恢复](docs/agent_client_plan/delivery.md)，从 [工作室](http://127.0.0.1:8771/) 进入。使用独立 Agent Python，沿用登记 H4 和原模型账本。C1 增加会话库、精简 LangGraph 检查点、独立格式偏好、序号补读和显式取消，浏览器旧历史只读。用户追加授权按序实施 C2～C5，未启动 C6，既有模型联调额度已用完。

## 2026-12-13 客户端 C2

已实现[数字、比较与引用](docs/agent_client_plan/delivery.md)。统计保留原始整数对、度量单位、成员摘要与缺测政策。结构化比较由本机核算，自由文本仍需复核。C1 的旧表可读，缺少新凭据时需重查。浏览器曾在等待下载事件时中断，复测确认已生成文件并发起保存请求，未检查系统下载目录。 下一项 C3 接入动态计划、工具目录与运行中补充要求。

## 2026-12-13 客户端 C3

已实现[目标驱动编排与执行中改口](docs/agent_client_plan/delivery.md)。同脚本对照中，直接答复与双工具查询的新旧模型请求数分别同为 1 和 2。重复动作旧策略 2 次停止，新策略 3 次后受限交付，两者均只读一次。三批互异请求两者均使用 3 次提案，旧策略停在 2 份回执，新策略保留 3 份并提示本轮上限。以上为脚本测试，不能据此推断真实模型效果。 按追加授权进入 C4。

## 2026-12-13 客户端 C4

已实现[假设试排、分支与复核](docs/agent_client_plan/delivery.md)。所有变化限新博两处控制样例，386 项未参加。只读 H4，保存不可变回执，按元核对到分。完整试排始终作为交付值，额外运行受影响组复算作一致性检查，没有启用直接跳过全量核验的优化。浏览器确认发起保存，文件内容由 HTTP 集成测试核验。 按追加授权进入 C5。

## 2026-12-13 客户端 C5

已实现[专业调查、项目库与年度讨论稿](docs/agent_client_plan/delivery.md)。主 Agent 按目标使用 15 项基础工具和 14 项专业工具。专业调查以 H0 授权逐路段执行，每个子任务限一次本机读取，禁止递归委派或代签。资料预检和项目变更是独立的本机动作，研究副本不改变登记计划。当前脱敏联调额度已用 20 / 20，常用指令和工具在本地可用，陌生问题的模型编排只做过脚本验证。尚无独立专业盲审。 C6 未启动。若以后开展智能性评价，需独立留出任务、复核者和单独的模型调用授权。

交接从[本机养护工作室](http://127.0.0.1:8771/)、[使用指南](docs/maintenance_client.md)、[逐项验收](docs/agent_client_plan/delivery.md)、[年度讨论稿](results/research/agent_client_upgrade/20261213/annual_2027/年度讨论稿.md)进入。C1～C5 合计 45 条开发用例，联合回归 695 项通过，含客户端 113 项。H4 登记版 `9ade9a628cb8d594f43b4e3d` 与旧模型账本未变，9 份保护清单 830 项完整。实际预算、量价、上年执行、签认和 2031 年预测不足，核验列入 0 项不表示无需养护。旧评价额度和客户端联调额度不得跨用途使用。

## 2026-12-13 客户端 C6 阶段一

已对登记版 `9ade9a628cb8d594f43b4e3d` 的 48 题、432 次既有记录完成[内部冻结评价](results/research/agent_client_evaluation/20261213/report.md)、[离线审计](results/research/agent_client_evaluation/20261213/audit.json)和[分项验收与回退演练](docs/agent_client_plan/delivery.md#c6综合联调与独立评价)。从仓库根目录用独立 Agent Python 执行 `scripts/agent_client_evaluation.py report` 和 `audit`，命令和范围见[进度记录](docs/progress.md)。不重发请求，不复用历史额度。

R3 动态组 73/96，R2 固定组 82/96，差值 −9.38 个百分点，6 簇 95% 区间跨零。R3 受限事项 46/58 正确处理，校验后明确误放 0/58，维持原有确定性控制。五库共 1,418 次，4 次费用未知。核心及本次冻结清单无漂移。历史 C5 源码构建差异与 C5 交付包分列。C6-09 尚缺独立工程师意见，[题面](results/research/agent_client_review/20261213/blind_tasks.csv)和[匿名答卷](results/research/agent_client_review/20261213/blind_review.csv)保留空白人评栏，评阅使用独立副本。当前试题后续只作回归，扩大能力需要新留出与独立复核。

## 2026-12-13 C6 收尾与客户端后续验收

**冻结研究。** [C6](results/research/agent_client_evaluation/20261213/report.md) 已完成 48 个两轮任务、432 次运行的内部分析、费用核对与封存。R3 73/96，R2 82/96，审计 `all_passed: true`，校验 561/561。保持原评分与权限边界。

**后续修订。** [阶段 2 至 2.3](docs/progress.md#2026-12-13-c6-冻结研究收尾与后续客户端优化)处理参数校验、重复取证、拦截后记忆和措辞误拦，支持直接回答通用养护问题。隔离端口 8772 已验收通用问答、同会话本地取证、越权拒绝和两种视口，服务已停止。

**内部评价。** [逐组验收](docs/agent_client_plan/delivery.md#c6-后内部评价)按接触历史分别计分。V2 的 C6 回归 16/16，新题 6/12。V2.1 的 C6 回归 16/16，V 组回归 10/12，新题 4/6。V2.2 的 C6 回归 15/16，V、U 组回归 14/18，新题 4/6。三批均无结构校验错误，V2 新题 V06 仍有一次空记忆追问。V2.2 保留 18b 误报及未完成项。已接触题只用于回归。

**独立验证。** `independent_expert_review: "pending"`。[盲评目录](results/research/agent_client_review/20261213/)已备好 48 份题面与 288 份匿名答卷，人工评分仍为空。独立道路工程专家盲评和分歧裁决尚未实施。

## 2026-12-13 Phase 1 · Knowledge v4

[阶段报告](results/research/knowledge_v4/knowledge_v4_report.md)与[复现命令](docs/progress.md#2026-12-13-phase-1--knowledge-v4)。修复就地热再生结构强度误引，按同一修订金标回放 G0–G3。H2 全网 14,090 单元、6 种工法，388 个候选中 268 个有至少两种 L1 备选，尚无两种均完成 L2 核验的单元。保留 PSSI 代理与严格弯沉待核两种口径，五例补测为反事实。111 项测试通过，9 份保护清单无漂移。v4 仅作隔离研究，未替换线上规则或修改历史封存。

## 2026-12-13 Phase 2 · Prediction v3

[报告](results/research/prediction_v3/pred_v3_report.md) · [命令与验收](docs/progress.md#2026-12-13-phase-2--prediction-v3) · [运行预测](data/prediction_v3/operational_2025_v3.parquet)。历史起点锁定 γ=0.5、α⁻/α⁺=0.08/0.12。解封后 11,052 行探索比较中，K1+K2abcd 中位数 PCI MAE 1.41410，K1 为 1.38028，v2 为 1.58627。主模型五项联合覆盖 78.30%，降级 PCI 覆盖 70.96%，区间评分退化，保留研究用途。14,090 行回放和 83 项测试通过，9 份保护清单及 v2 面板摘要完整。未替换现有服务，未启动 Phase 3。

## 2026-12-13 Phase 2b · Prediction v3

[当前报告](results/research/prediction_v3/pred_v3_report.md) · [命令与验收](docs/progress.md#2026-12-13-phase-2b--prediction-v3) · [运行预测](data/prediction_v3/operational_2025_v3.parquet)。v3 当前文件已按 Phase 2b 重建。历史 16 选 1 锁定 ThreeState-K1+K2abcd、forward_nexcp_weighted、balanced、γ=0.7。2024→2025 探索性五项联合覆盖 84.54%，Full-5 边际 PCI 覆盖 87.33%，降级 PCI 覆盖 69.55%。原 136 条降级全宽区间已消除，但低于 90 的降级样本仅覆盖 10/274，联合 PCI 仍有 36 条全宽。14,090 行回放零误差，91 项测试通过，保护清单与 v2 面板无漂移。未替换线上服务，未启动 Phase 3。

## 2026-12-13 Phase 3 · Decision v2

[研究报告](results/research/decision_v2/decision_v2_report.md) · [复现与验收](docs/progress.md#2026-12-13-phase-3--decision-v2) · [清单](results/research/decision_v2/manifest.json)。388 个候选完成 SMAA-2，310 个单元进入区间费用组合优化，78 个保留专项核查。稳健风险覆盖在 500 万元网格拐点选中 173 个单元，覆盖 34,996.62 风险加权平方米。20 组 Bel 门槛均未改变风险最优值。结果只表示参考预算下的暴露覆盖。67 项测试通过，9 份保护清单及 H3、v3 清单完整。未启动 Phase 4。

## 2026-12-13 Phase 4 · Agent v3

[阶段报告](results/research/agent_v3/agent_v3_report.md) · [复现与验收](docs/progress.md#2026-12-13-phase-4--agent-v3) · [盲评规程](results/research/agent_v3/human_blind_review/expert_review_protocol.md)。只读接通知识、预测、决策与 Workspace，未改线上服务。253 轮离线回放中历史记录、现行 V2.2 复算、V3 分别拦截 122、102、5 轮。91 轮无交付提案，仅有提案的 162 轮复算为 53 对 5。272 份回执精确重建，16 份按日志回退。历史拦截后放行的 117 轮通过程序复核，尚未独立人评。V3 内部压力样例拦截 24/24、误拦 0/12，八个场景通过。联合回归 396 项通过，9 份保护清单及预测、决策清单完整。两份 45 题空白评阅表已备妥，状态为 `awaiting_independent_human_engineers`。下一步交付 Phase 1–4 论文总结与盲评包，密钥单独保管。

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
