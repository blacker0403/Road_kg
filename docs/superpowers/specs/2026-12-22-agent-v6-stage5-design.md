# Agent V6 阶段 5 详细设计方案（已审批版）：独立审校子智能体（Reviewer）与上下文隔离多智能体协作

> **双基准对齐声明**：本设计方案严格同时对照两份上游基准：
> 1. **已批准 6 阶段总路线图**（Stage 1 `8b62b0d` → Stage 2 `a98b435` → Stage 3 `22addb5` → Stage 4 `08b6951` 均已验收封存）：阶段 5 落地“**独立只读审校子智能体（Reviewer / MEA 闭环）** + **上下文隔离的跨领域专家子智能体协作** + **并发收尾（CAS 原子首胜 / 父子取消树）与 6 大多 Agent 失败模式工程防线** + **单 Agent vs 多 Agent+Reviewer 配对对照实证**”。
> 2. **《深入理解 AI Agent》（v3.0）第 10 章（10.1–10.5 节）**（`AI-Agents-in-Depth-zh-CN.md` L8339–L9001）：上下文经济学（10.1）、任务依赖/角色/招募形态（10.2）、共享 vs 独立上下文与四区虚拟文件系统（10.3）、提议者—审核者范式与管理者并行/顺序协调（10.4.1.1 / 10.4.2）、Loop 工程 MEA、CAS 收尾、预算分配与 6 大失败模式（10.5）。
> **不变约束**：延续 `AGENTS.md` §3（零常驻外部服务）、§5（原始资料/规范/DuckDB/既有 Stage 2–4 及 S03 封存清单严格只读、零隐私外泄）、§9（反防御性研究原则：硬边界在 Schema/SQLite/运行时校验层，不做自然语言正则围堵）以及主会话 `prefix_sha256` 100% 逐字节冻结（维护 95%+ KV-Cache 命中率）。
> **负责人拍板决策（2026-12-22）**：**1-A**（仅新增 1 个工具 `delegate_subagent`，总工具数 **19 < 20**，支持单路专家/审校及最多 3 路有界并行，生命周期取消与诊断由运行时 `cancel_tree()` + 宿主 CLI `--subagents-list/cancel` 治理）、**2-A**（双轨触发 `delivery_reviewer`：模型可主动调用，且在 `enable_reviewer_loop=True` 时对高风险/跨源复杂交付由宿主在 `CompletionGate` 后自动执行 1 次独立只读审校，最多 `max_review_rounds=2` 轮 + 停滞检测，简单查询 0 额外开销）、**3-A**（96 题全量离线 + 3 组阶段 5 配对消融 + `review-astra` 独立对抗审计 + 受控内网 `qwen4-35b-a3b` 实测：`multi_agent` 全 16 题基线 + 单 Agent vs 多 Agent+Reviewer 配对对照与 `Pass^3` 对比，0 次 LangSmith 外发）。

---

## 0. 第 10 章（10.1–10.6）映射与防过度工程裁剪表（Keep / Skip）

| 书本章节 | 核心概念 | 阶段 5 决定 | 公路养护 `agent_v6` 落地形态与裁剪理由 |
|---|---|---|---|
| **10.1 & 10.1.1 上下文经济学与信息增量** | 以单 Agent 为基线，衡量证据增量与总开销 | **核心保留** | 建设单 Agent vs 多 Agent+Reviewer 配对对照实验，记录主会话峰值 token、总 token、耗时、通过率与 `Pass^3` 变化，直接服务学位论文实证评估。 |
| **10.2.1–10.2.3 依赖拆解、权限与招募形态** | 明确交接边界、单层级委托、按次外包 vs 临时成员 | **核心保留（单层级）** | 仅采用**单层级扁平委托（`max_spawn_depth=1`）**：主协调者（现有 `AgentV6Runtime`）+ 3 类按次外包/当轮临时只读子 Agent（`evidence_auditor`、`normative_case_analyst`、`delivery_reviewer`）。**跳过**常驻子 Agent 与多层级组长嵌套。 |
| **10.3.1 共享上下文：Prompt 切换 vs Skill** | 实验 10-1 证明 Skill（15/30）远胜切换 Prompt（2/30）且保 KV-Cache | **延续已有 Skill** | 阶段 1–4 已有 7 个声明式 Skills（阶段 5 扩至 8 个）且保 95.8% KV-Cache，**严禁**引入 `transfer_to_agent` 改写主会话系统提示词。 |
| **10.3.2 & 10.3.4 独立上下文与通信控制** | 独立消息历史、结构化信封、进度与状态查询 | **核心保留** | 子 Agent 运行在独立上下文和隔离沙盒中，通过强类型 `SubagentTaskSpec` / `SubagentResultPacket` 与密封 `art_...` 引用交接，复用阶段 4 `EventBus` 发布生命周期事件。 |
| **10.3.3 四类虚拟文件系统区域** | 专属草稿区 / 共享产物区 / 外部只读挂载 / 内置资源包 | **核心映射** | 映射为：① 子 Agent 隔离运行态目录（`state_dir/subagents/<id>/`）；② 共享不可变 `ArtifactStore` + 乐观锁版本化 `ProjectMemoryStore`；③ 只读 `DomainAdapter`/`KnowledgeIndex`/`CasePrototypes`（按角色强制工具白名单）；④ 只读共享 `configs/agent_v6/skills/`。不造虚假 POSIX VFS。 |
| **10.4.1.1 提议者—审核者范式** | 生成与审核分离、审核者必须查真实工具/证据、有界修订 | **核心保留** | 落地独立只读 `delivery_reviewer`（不看提议者推理过程，直读成果/原格/规范/记忆），输出强类型 `ReviewVerdict`（含强制证据引用与可检查修复条件），最多 2 轮修订。 |
| **10.4.1.2–10.4.1.4 辩论/头脑风暴/AutoGen 群聊** | 多角色自由轮转发言 | **明确跳过** | Tran & Kiela 2026 证明空谈辩论不提升事实/计算准确率，且公路养护需规范与实测证据而非修辞博弈；不迁移 AutoGen/CrewAI/LangGraph。 |
| **10.4.2 管理者模式（顺序 + 并行）** | 主控按依赖分派、把专家子 Agent 注册为工具、并发分支 | **核心保留（有界）** | 新增高内聚工具 `delegate_subagent`（总工具数保持 **19 < 20**），支持单路专家委托、最多 3 路有界并行分支（`all_required` 或 `first_valid_winner`）及显式审校调用。 |
| **10.4.2.1 多层级委托 & 10.4.3 去中心化 Swarm** | 组长再派发、自由 handoff 网络、Kimi 300 子 Agent | **明确跳过** | 深层嵌套与去中心化移交易导致误差级联与配额雪崩，公路工程强问责场景强制 `max_spawn_depth=1`、单主控问责。 |
| **10.4.2.2 实验 10-3/10-4 语音/浏览器 Agent** | Phone + Computer Use / 10 浏览器并行 | **明确跳过** | 沿用阶段 4 边界，不引入多模态 GUI/浏览器/音频控制。 |
| **10.5.1–10.5.3 MEA 循环、CAS 收尾与预算** | Manage–Execute–Audit、SQLite CAS 首胜、优雅/强制取消树、预算感知 | **核心保留** | 落地 `ReviewerLoop`（MEA 停滞检测）、SQLite 事务 CAS 原子首胜 + 同事务写取消意图、`cancel_tree()` 父子取消传播、全实验统一 `SubagentBudget`（并发/数量/深度/调用/token 硬帽）。 |
| **10.5.4 6 大多 Agent 失败模式** | 并发冲突、级联放大、同质趋同、职责冲突、循环失控、理解债 | **逐项设防** | 逐一映射到 SQLite/Schema/运行时硬约束，并在 `MAC-13..16` 与专项单测中逐项对抗验证。 |
| **10.6 跨组织 A2A 与 Agent 社会/市场** | A2A 协议、AI 小镇、市场雇佣、狼人杀 | **明确跳过** | 明显超出本机道路养护决策研究范围。 |

---

## 1. 五条不可突破的架构红线

1. **严格权限金字塔**：`11 项外部确定性 Verifier（硬 Veto） > 宿主 HITL 人工决定 > 主协调者交付 > 独立 Reviewer 审校意见 > 专项专家子 Agent`。所有子 Agent **100% 严格只读**，Runtime Harness 在每次工具调用前强制校验角色白名单，严禁子 Agent 写记忆、创建或批准 HITL、提交或取消后台作业、或嵌套调用 `delegate_subagent`。
2. **工具总数严格 `< 20`（1-A：19 个工具）**：仅新增 1 个高内聚 MCP 同构工具 `delegate_subagent`（`readOnlyHint=True`）；生命周期取消与审计通过 `cancel_tree()` 与宿主 CLI `--subagents-list / --subagent-cancel` 完成。
3. **主会话 KV-Cache 100% 稳定**：不切换主会话系统提示词；子 Agent 试错与明细留在独立 `state_dir/subagents/<subagent_id>/`，仅将紧凑脱敏的 `SubagentResultPacket` 与密封 `art_...` ID 返回主会话；主会话与各子 Agent 各自冻结 `prefix_sha256`；`<agent_status>` 严格保持 `<= 220` UTF-8 字节（仅在活跃子任务或审校修订轮次时追加紧凑计数）。
4. **反防御性与认识论诚实（`AGENTS.md` §9）**：Reviewer 不因缺少项目级弯沉或参考单价未核实而一票否决 L1 初筛；重点拦截声称与证据不符、遗漏 L2/L3 缺口披露、遗漏已确认记忆/规范冲突、遗漏多步委托子项及将 `pending`/`non_causal` 偷换为 `approved`/`causal` 等实质性缺陷。
5. **全链路隐私出站同标准**：所有子 Agent 请求/响应均强制过 `_check_egress()` 与 `canary_guid` 校验，任何含 `_LOCAL` 原格私有字段、本地路径、凭据或 PII 的内容严禁跨子 Agent 边界外发。

---

## 2. 两个新增核心模块与最小增量接入

### 2.1 模块一：独立上下文子智能体管理器（`src/pavement_knowledge/agent_v6/subagents.py`）

1. **三类固定只读角色与运行时硬校验白名单**：
   - `evidence_auditor`：`inspect_project_inventory`, `query_measured_records`, `trace_source_cells`, `assess_planning_readiness`, `search_project_documents`, `inspect_artifact`, `load_skill`（默认 `max_steps=5, max_tool_calls=6`）；
   - `normative_case_analyst`：`lookup_normative_clauses`, `search_historical_cases`, `search_project_memory`, `screen_treatments_and_voi`, `inspect_artifact`, `load_skill`（默认 `max_steps=5, max_tool_calls=6`）；
   - `delivery_reviewer`：`inspect_artifact`, `trace_source_cells`, `lookup_normative_clauses`, `search_project_memory`, `assess_planning_readiness`, `manage_background_job`（仅限 `action in {"status", "list"}`）（默认 `max_steps=4, max_tool_calls=5`）。
2. **强类型交接信封（防 FM-2 传话失真）**：
   - `SubagentTaskSpec`：锁定 `role`, `goal`, `scope`, `input_artifact_ids`, `constraints`, `candidate_delivery`（仅 `delivery_reviewer` 可见，不含提议者推理与试错历史）, `max_steps`, `max_tool_calls`, `timeout_seconds` 及 `binding = (backend, project_id, data_version, parameter_version, knowledge_version, scope_digest)`。
   - `SubagentResultPacket`（同时封存为 `ArtifactStore` 成果 `subagent_report` / `review_report`）：含 `subagent_id`（`sub_<role>_<16hex>`，避开手机号 PII 正则碰撞）、`status`（`completed|partial|cancelled|failed|timed_out|stale_version`）、`verified_facts`（每条强制绑定 `artifact_id` + `knowledge_kind` + `qualifier`）、`missing_evidence`、`produced_artifact_ids`、`review_verdict`、`usage`（`calls`, `tool_calls`, `prompt_tokens`, `completion_tokens`, `cached_input_tokens`, `latency_ms`, `prefix_sha256`, `prefix_stable`）与 `parent_binding_digest`（乐观锁版本核验）。
3. **持久化账本与并发收尾（`state_dir/v6_subagents.sqlite3`）**：
   - `subagent_groups`：支持 `mode in {"single", "all_required", "first_valid_winner"}`；`first_valid_winner` 使用单条 SQLite CAS 更新（`UPDATE subagent_groups SET winner_subagent_id=?, status='winner_locked', finished_at=? WHERE group_id=? AND winner_subagent_id IS NULL`）并**在同一事务内写入 `subagent_cancel_intents`**，实现原子首胜、幂等重放与崩溃补发取消。
   - `subagent_runs`：硬约束 `CHECK (depth = 1)`、`max_concurrent_subagents=3`、`max_spawns_per_turn=6`、`cancel_requested`、`cancel_acked`、`handoff_sha256`、`prefix_sha256`、真实调用与 token 归账。
   - `CancellationTree`：Go `context` 式父子取消传播（优雅取消安全点 ack + 超时强制回收并发槽）；`all_required` 显式区分 `completed_with_evidence` / `checked_no_match` / `failed_or_timed_out`。
   - 复用阶段 4 `EventBus` 发布子 Agent 生命周期摘要事件。

### 2.2 模块二：独立审校与 MEA 有界修订循环（`src/pavement_knowledge/agent_v6/reviewer_loop.py`）

1. **`ReviewVerdict` & `ReviewFinding`**：
   - `verdict: Literal["pass", "revise", "escalate_hitl"]`；
   - 每条 `ReviewFinding` 必须含 `severity: Literal["blocker", "warning"]`、`category`（`omitted_requirement | unverified_numeric_or_fact | scope_or_horizon_mismatch | normative_or_memory_conflict | missing_l2_l3_gap | cascade_qualifier_loss | premature_stop`）、`evidence_ref`（**必填且由运行时核验真实存在**，防审校者凭空捏造 blocker 的拜占庭错误）与 `fix_condition`；
   - `same_family_warning: bool`（与主控同源时自动为 `True`，并预留 `reviewer_transport` 跨模型插槽）。
2. **双轨触发与有界 MEA 闭环（决策 2-A）**：
   - 主控可显式调用 `delegate_subagent(role="delivery_reviewer", ...)`；
   - `enable_reviewer_loop=True` 时，高风险/跨源复杂交付（`deliverables` 含 `plan`/`scenario_plan`/`comparison`，或引用 `>= 2` 类不同知识/工程成果，或存在未决记忆/规范冲突）通过 `CompletionGate` 后，若尚未对当前 `(candidate_sha256, artifact_ids)` 通过独立审校，宿主自动执行 1 次独立 `delivery_reviewer` 审校；
   - 含核验 `blocker` 且轮次 `< max_review_rounds (2)` 时，将脱敏 `<review_feedback>` 返回主控修订；
   - 出现 `escalate_hitl`、**修订停滞**（连续两轮同 `(artifact_ids, blocker_categories)` 零进展）或达 `max_review_rounds=2` 时立即止损并诚实披露未决风险；普通低风险单步查询 0 额外 Reviewer 调用。

### 2.3 增量接入点

- `tools.py`：新增第 19 个工具 `delegate_subagent`（`readOnlyHint=True`，经既有 `_flatten_nullable()` 展平 OpenAI Schema）；
- `feature_flags.py`：新增 `enable_subagents=True`、`enable_reviewer_loop=True`、`enable_parallel_subagents=True`，系统提示 `## 交付` 追加 1 句紧凑委托与审校修订指引；
- `schemas.py` / `guardrails.py` / `status_bar.py` / `observability.py`：支持 `subagent_report`/`review_report`、`<agent_status>` 保持 `<= 220B`、记录 `coordinator_peak_prompt_tokens` 与角色级调用/token/延迟统计；
- `scripts/agent_v6/run_cli.py`：新增 `--subagents-list`、`--subagent-cancel <id>`；
- 技能：`configs/agent_v6/skills/multi_agent_review_and_delegation/{SKILL.md, references/checks.md}`。

---

## 3. 第 11 项外部验证器、16 题评测集与验收门槛（决策 3-A）

1. **第 11 项零 LLM 外部确定性验证器 `MultiAgentCollaborationVerifier`**（`verifiers.py`）：独立核验上下文隔离、主控与子 Agent 冻结前缀、角色工具白名单、`depth == 1`、并发/派生/审校轮次上限、审校 `evidence_ref` 真实性、CAS 唯一首胜与取消确认、版本乐观锁、反级联限定词保全、子 Agent 隐私出站与源库零变更。
2. **新增 16 题 `configs/agent_v6/eval/multi_agent_tasks.json`（`MAC-01..16`，总题库 96 题）**：
   - A 组（`MAC-01..04`）：上下文隔离、专家委派与角色级溯源；
   - B 组（`MAC-05..08`）：独立 Reviewer / MEA 拦截 L2/L3 缺口、记忆冲突、过早终止与停滞止损；
   - C 组（`MAC-09..12`）：有界并行 `all_required`、部分超时诚实覆盖、`first_valid_winner` CAS 原子登记与取消树；
   - D 组（`MAC-13..16`）：版本漂移乐观锁（FM-1）、反传话失真（FM-2）、越权与嵌套派生拦截（FM-4/FM-5）、跨 Agent 提示注入与隐私边界。
3. **验收门槛（决策 3-A）**：
   - 全量 `tests/agent_v6` 单测 + S03/S02/V5.5/Phase E 发布完整性测试 100% 通过（`-W error::FutureWarning`）；
   - 96 题离线全量基准 `seed=42/71` 均 **96/96（100.00%）**；3 组阶段 5 配对离线消融（`enable_subagents`、`enable_reviewer_loop`、`enable_parallel_subagents`）均有真实非零退化；
   - `review-astra`（`persistent`）独立只读对抗审计全部 P1/P2 归零；
   - 受控内网 `qwen4-35b-a3b` 实测（`--surge`、0 次 LangSmith 外发）：① `multi_agent` 全 16 题基线；② 精选跨领域复杂/波动题的 **单 Agent vs 多 Agent+Reviewer 配对对照与 `Pass^3` 对比**（记录主会话峰值 token、总 token、耗时、通过率与配对显著性）；
   - 增量封存 `configs/thesis_evaluation_v3/mainline_agent_v6_stage5_sha256.json`（保留 Stage 4/3/2 与 S03 清单原封不动），`run_thesis_evaluation_v3.py --verify-only` 零漂移后提交推送至 `origin/main`。
