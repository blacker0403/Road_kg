# Agent V6 阶段 1 详细设计规格（工具 ACI + 上下文工程内核）

> **状态**：负责人已确认边界（2026-12-21），进入阶段 1 实施。
> **理论依据**：《深入理解 AI Agent》（v3.0）前言、第 1.2–1.3 节、第 2 章核心（2.2–2.7.5）与第 4 章核心（4.1–4.2、4.5–4.6）。
> **隔离红线**：新增独立包 `src/pavement_knowledge/agent_v6/`、`configs/agent_v6/`、`scripts/agent_v6/`、`tests/agent_v6/`。严禁修改 `agent_v5`、`agent_s02`、`agent_s03`、`knowledge_v4_1`、`prediction_v3_1/v3_2`、`decision_v3`、`data/raw/`、`data/standard/`、`databases/`、`.env`、`.venv`、`pyproject.toml`、`uv.lock` 及 Phase E 冻结清单。

## 1. 已确认的设计决策

1. **双数据源只读适配**：`domain_adapter.py` 同时只读适配 **`agent_s03` SQLite 版本化沥青项目**（`Store` / `snapshot` / `Queries`）与 **现有 `WorkspaceManager` 地区/内置 7 条高速示范路网项目**（`WorkspaceManager` + `tools_knowledge` / `tools_prediction` / `tools_decision` / `agentic_v5_3.tools`）。
2. **主联调模型与传输层**：默认以内网 **`qwen4-35b-a3b`** 为主联调模型（复用 `private_qwen.Endpoint` 的 LAN/Surge 固定解析、TLS 校验和独立 SQLite 额度账本，走原生多轮 `tool_calls`）；离线测试与回归强制使用 `OfflineMockTransport`（0 网络调用）；同步预留 `DeepSeekTransport` 适配口。
3. **阶段 1 交付形态**：先交付 **CLI + 离线确定性回放器**，不提前开发独立 Web 前端（留到评估基线稳定后或阶段 4 再挂独立端口）。
4. **MCP 策略**：阶段 1 采用 **进程内直接调用 + MCP 同构工具契约**（标准 JSON Schema `inputSchema`/`outputSchema`、纯 JSON `ToolReceipt` + `artifact_id`、只读/幂等注解、宿主注入会话作用域），不新增依赖也不起独立 MCP 进程，保留后续薄壳零改造暴露 MCP Server 的能力。

## 2. 核心架构（`Model + Harness`）

### 2.1 第 4 章核心：11 个高内聚 MCP 同构领域工具（`tools.py` + `domain_adapter.py`）

工具顺序固定不变（保护 KV Cache 前缀），全部为只读或会话临时只读计算（零写原库/零审批签发/零跨项目访问）。所有工具入参均由 Pydantic 严格校验（`extra="forbid"`），回执统一返回 `ToolReceipt`；大表格完整落盘 `ArtifactStore`，进入上下文的回执硬上限 ≤ 2,500 字符、预览 ≤ 15 行，截断时显式标明 `truncated=True`、`total_rows` 与 `inspect_artifact` 续读参数。

1. `inspect_project_inventory`：盘点已发布项目版本、原表清单、年度/路线/方向/车道覆盖、缺失/实测零/冲突/非沥青排除统计及已保存参数版本（产物 `inventory`）。*排除边界*：不做规划适用性结论或预测。
2. `query_measured_records`：按路线、管理段、方向、车道、桩号区间、年份、指标阈值筛选/分页查询实测事实与分组汇总，保留原行号与口径（产物 `measured_query`）。*排除边界*：不查预测值或原表单元格校验。
3. `trace_source_cells`：按 `fact_id` / `row_key` / `artifact_id + row_indices` 回读原始文件、工作表、物理行列原格与数据摘要（产物 `cell_trace`）。*排除边界*：不用于全表统计，单次 ≤ 50 条。
4. `assess_planning_readiness`：专门评估 L1 初筛、L2 计价比选与五年预测前置条件（同址相邻年配对数、预算/宽度/单价缺口）（产物 `readiness`）。*排除边界*：不生成预测曲线或施工方案。
5. `screen_treatments_and_voi`：按已审核规范规则执行分流（预防候选/修复复核/仅 PCI 补检/常规监测）、L1/L2/L3 适用性分层与补测组合 VoI 排序（产物 `screening`）。*排除边界*：不做资金分配；缺 L2 时保留 L1 与补测包，严禁一缺全否。
6. `lookup_normative_clauses`：按标准号、条款号、工法或病害检索本地已审核规范原文锚点与规则卡（产物 `normative_refs`）。
7. `run_performance_forecast`：执行真实性能衰减预测（`agent_s03` 多年度沥青项目按同址相邻年配对执行基线衰减推演并单列缺基期段原因；`WorkspaceManager` 地区/示范项目调用 `regional_forecast`/`library_scenarios`/`tools_prediction`），严格 `as_of_year` 因果截断，标注 `knowledge_kind="model_prediction"`（产物 `forecast`）。
8. `generate_maintenance_plan`：在显式约束下生成只读候选养护项目库与连续施工段方案（`WorkspaceManager` 复用 `preview_maintenance_library`/`decision_v3`/`portfolio_v2`；`agent_s03` 缺计价/预测支持时返回分层 L1 需求清单与明确缺口，不编造报价），不覆盖正式项目库（产物 `plan`）。
9. `compare_scenarios_and_sensitivity`：对会话内已有 `artifact_id` 列表做同口径对照与敏感性分析（产物 `comparison`）。*排除边界*：不能凭空新建方案。
10. `inspect_artifact`：按 `artifact_id` 分页读取、筛选、排序既有产物明细，**不触发重算**。
11. `load_skill`：按 `skill_id` 加载 Layer 2 正文或 Layer 3 `references/` 参考资料，以 `tool` 消息追加到上下文。

### 2.2 本地产物库（`artifact_store.py`）

- 隔离存储于 `--state-dir` 下的 `v6_artifacts.sqlite3` + `artifacts/{session_id}/{artifact_id}.json`，只增不改。
- `ArtifactMeta` 记录：`artifact_id`、`session_id`、`created_turn`、`tool_name`、`artifact_kind`、`status`（`complete|partial|empty|superseded`）、`knowledge_kind`、`project_id`、`data_version`、`parameter_version`、`scope_digest`、`scope_summary`、`row_count`、`key_metrics`、`storage_path`、`content_sha256`。
- 当后续轮次范围变化时，通过比对 `scope_digest` 在状态栏标记 `scope_match=false` 或 `superseded`，杜绝拿旧范围表充数。

### 2.3 第 2 章核心：上下文工程、ReAct 循环与护栏

1. **KV Cache 友好布局与 Qwen/DeepSeek 模板适配（`context_manager.py` + `transport.py`）**：
   - 冻结前缀：`system_prompt.md` + 固定排序的 5 个 Skill Layer-1 目录 + 固定排序的 11 个工具 JSON Schema。严禁在 `system` 中注入时间戳、动态统计或会话变量。
   - 逐字节持久化每次实际发送给模型的消息摘要，会话恢复时原样重放。
   - **关键协议适配**：新用户回合将 `<agent_status>` 合并在真实 `role="user"` 消息尾部（`<user_request>` + `<agent_status>`）；**回合内多步工具推进时，将更新后的 `<agent_status>` 附在最后一条 `role="tool"` 返回尾部，绝不插入合成 `role="user"` 消息**，避免 Qwen Chat Template 截断活跃思考链或触发 DeepSeek 400 错误。同轮内完整回传协议要求的 `reasoning_content`。
2. **代码维护的 Agent 状态栏（`status_bar.py`）**：
   - 确定性派生，严禁模型估算。包含：项目/数据版本/参数版本/只读模式、当前生效 `active_scope`（含 `inherited_from_turn`）、完整 `artifact_ledger`（ID/类型/状态/范围匹配度/行数/一句话摘要）、本轮缺口提示（如用户请求“五年预测”但尚无匹配 `forecast` 产物）、已加载 `loaded_skills`、步数与工具调用预算计数。
3. **3 层渐进披露 Skills（`skills.py` + `configs/agent_v6/skills/`）**：
   - 首批 5 个：`data_inventory_audit`、`five_year_deterioration_forecast`、`normative_treatment_screening`、`portfolio_plan_and_budget_tradeoff`、`artifact_review_and_cell_trace`，每个包含带 YAML frontmatter 的 `SKILL.md` 及至少 1 份 `references/*.md`。
4. **原生 ReAct 循环、防提示注入、熔断与交付门禁（`loop.py` + `guardrails.py`）**：
   - 默认 `max_steps=8`、`max_tool_calls_per_turn=12`；相同 `(tool_name, canonical_args)` 连续失败 2 次自动熔断；单轮互不依赖只读调用按序并发执行。
   - 外部文本（表头、随件备注、报告摘录）统一包裹 `<untrusted_source source_id="..." kind="...">`。
   - **Completion Gate（确定性外部交付门禁）**：模型准备输出最终回复前检查——① 引用的 `art_*` 必须存在；② 若回复宣称已生成/交付“五年预测表”或“养护方案”，`artifact_ledger` 必须存在匹配当前范围的非空 `forecast` / `plan` 产物（只有 `readiness` 时强制打回继续执行！）；③ 拦截声称已入库/签发/修改原表的越权表述；④ 超步数仍未通过门禁时诚实降级为 `delivery_status="incomplete"`。
5. **L1–L4 分层上下文压缩（`context_manager.py`）**：
   - L1 入口硬上限（≤ 2,500 chars / 15 rows）；L2 噪声清洗；L3 超过预算 75% 成批归档旧轮次（保持最近 2 轮完整 `tool_calls`/`tool` 配对，保留项目绑定、约束史、全部 `artifact_id` 与失败原因，清除受影响的旧 `reasoning_content`）；L4 超长会话交接摘要卡。

## 3. 阶段 1 验收标准

1. `tests/agent_v6/` 离线全绿（0 外部调用）：
   - 11 个工具 ACI 契约、MCP 同构导出检查、参数保真、截断分页、只读权限隔离、`agent_s03` 与 `WorkspaceManager` 双源只读适配；
   - 状态栏确定性派生、产物台账 `scope_match`/`superseded`、前缀字节级 SHA-256 跨轮不变性、回合内无合成 `user` 消息校验、75% 阈值批量压缩保真；
   - 3 层 Skill 渐进加载、提示注入隔离、重复错误熔断、Completion Gate 拦截虚假“五年预测已交付”；
   - **S01 五轮失败回放完整跑通**（盘点 → 实际五年预测 10/12 段+2 段缺基期原因 → 零重算查阅预测表 → 扩范围至全路段 12 段明细 → 质疑完成状态与原格核验）。
2. 独立只读检查证实受控数据目录与 `agent_s03` 原库零写入，Phase E `--verify-only` 为 `drift=[]`。
3. 隔离临时目录 + 独立小额账本下，使用内网 `qwen4-35b-a3b` 完成至少 1 次真实端到端多轮合成数据探针并核对完整 Trace。
