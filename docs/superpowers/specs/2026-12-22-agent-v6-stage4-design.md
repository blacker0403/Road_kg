# Agent V6 阶段 4 详细设计方案（已审批版）：异步长任务、可打断交互、结构化 HITL 与 7B 可靠性/裁判评测

> **双基准对齐声明**：本设计方案严格同时对照两份上游基准：
> 1. **已批准 6 阶段总路线图**（Stage 1 `8b62b0d` → Stage 2 `a98b435` → Stage 3 `22addb5` 均已验收封存）：阶段 4 覆盖“**长计算异步句柄化与主会话/执行器解耦** + **取消/队列/并行安全点切换与故障恢复** + **结构化 HITL 确认卡片/超时/幂等闭环** + **第 7 章 7B 多运行 `Pass^k` 稳定性基线与带一票否决（Veto）的 LLM-as-a-Judge 工程 Rubric**”。
> 2. **《深入理解 AI Agent》（v3.0）对应章节**（`AI-Agents-in-Depth-zh-CN.md`）：第 6.2 节、第 4.7 节、第 7.2 节与第 7.5.1 节。
> **不变约束**：延续 `AGENTS.md` §3（零常驻外部服务）、§5（原始资料/规范/DuckDB/既有封存清单严格只读、零隐私外泄）、§9（反防御性研究原则：硬边界在 Schema 与宿主 API 层，不做自然语言正则围堵）以及 `prefix_sha256` 逐字节冻结（维护 94%+ KV-Cache 命中率）。
> **负责人拍板决策（2026-12-22）**：**1-A**（进程内隔离执行池 + 协作取消 + SQLite 持久恢复 + 真实子进程 `SIGTERM` 打断恢复探针）、**2-A**（离线 80 题全量 + 确定性裁判 + 受控内网 `qwen4-35b-a3b` `async_hitl` 16 题 + 6 题 `n=3` `Pass^3`/`Pass@3` + 8 题/4 探针 Qwen Judge 硬 Veto 校准）、**3-A**（精简 CLI + 宿主 API 治理，与 `--memory-confirm` 原子联动，不新开 Web 端口）。

---

## 0. 原路线图 × 书本第 6.2 / 4.7 / 7B 章映射与防过度工程裁剪表（Keep / Skip）

| 书本章节 | 原路线图承诺 | 阶段 4 决定 | 公路养护 `agent_v6` 落地形态与防过度工程边界 |
|---|---|---|---|
| **6.2.1 & 6.2.9 任务句柄异步工具** | 长计算异步句柄化（返回 `task_id`），兼容同步模型 API | **核心保留** | 内网主模型 `qwen4-35b-a3b` 为同步 Chat Completions 接口，按 `6.2.9` 落地“启动即返回 `job_id`”句柄模式；新增 `submit_background_job` + `manage_background_job`（统一状态/取回/取消/列表），原有同步工具 100% 保留零退化。 |
| **6.2.3 后台任务监控与节流** | 进展与完成事件推送，避免空轮询 | **精简保留** | 仅在阶段跃迁（25%/50%/75%/完成/失败/取消）发射 `job.progress` / `job.completed` 状态事件，不逐行推送日志；跳过 `monitor_shell` 通用 Shell 与外部定时 Cron 守护进程。 |
| **6.2.6 统一事件信封、去重与三进度分离** | 统一信封、去重键、三类故障恢复 | **核心保留（本地 SQLite）** | 在 `state_dir/v6_events.sqlite3` 实现只增收件箱（`inbox_events` + `(thread, dedupe_key)` 唯一去重）、分派游标（`dispatch_cursors`）与幂等发件箱（`outbox_intents`）；落实 `expires_at` 过期跳过、`kind="state"` 合并为最新态、`kind="message"` 绝不丢弃并编号批处理。**跳过** Kafka/SQS/飞书/企微外部总线。 |
| **6.2.7 主会话/执行器解耦与三策略路由** | 主会话管对话/范围/确认，执行器后台算完只传“摘要+ID”；支持取消/队列/并行 | **核心保留（确定性路由）** | 后台计算在隔离工作线程执行（另含 1 组真实子进程 `SIGTERM` 打断恢复单测），产成品落盘 `ArtifactStore`，仅向主会话事件箱回传摘要与 `artifact_id`；确定性规则处理三类策略（`cancellation`、`queued`、`parallel`）。**跳过**独立 Jev 分类模型。 |
| **6.2.10 模型原生异步（GPT-6 Astra）** | — | **明确跳过** | 当前联调基座为内网 `qwen4-35b-a3b`；状态机按 `6.2.9` 保持接口解耦。 |
| **6.3 语音 / 6.4 Computer Use / 6.5 机器人 / 6.2.5 虚拟手机** | 路线图已明确排除 | **明确跳过** | 公路养护决策已有结构化数据与计算接口，不引入多模态 GUI/音频/物理控制。 |
| **4.7 HITL 人工确认、超时与反馈留痕** | 结构化确认卡片、超时保守回退、幂等键、状态恢复 | **核心保留** | 新增 `request_human_confirmation` 工具 + 宿主 CLI 显式审批/补参接口；支持 5 类公路决策确认场景、`idempotency_key` 幂等防重放、`expires_at` 超时自动置 `approved=False, timeout=True` 并保持 L1 保守回退；完整决策理由持久化落库为阶段 6 反馈进化铺路。**子 Agent 派生（`spawn_subagent`）留待阶段 5（第 10 章）。** |
| **7.2.2 `Pass^k` 与 `Pass@k` 稳定性评估** | 多轮重复采样形成 `Pass^k` 基线 | **核心保留** | 在 `metrics.py` 与 `eval_harness.py` 中启用 `--runs N` 独立隔离多跑（每轮独立沙盒/会话，无状态污染），精确计算无偏组合 $\operatorname{Pass}^k = \binom{s}{k}/\binom{n}{k}$ 与 $\operatorname{Pass}@k = 1 - \binom{n-s}{k}/\binom{n}{k}$，单列波动题 `flaky_tasks` 与含重试/取消的真实成本。 |
| **7.5.1 带一票否决（Veto）的 LLM-as-a-Judge** | 公路工程 Rubric + 一票否决 + 偏差校准 | **核心保留（确定性否决优先）** | 设计 4 维 1–4 分公路养护工程 Rubric + **双层一票否决（外部确定性 Verifier 硬否决 + 裁判幻觉否决）**；内建长度偏差与位置交换校准探针；支持离线确定性裁判（0 外部调用）与受控内网 Qwen 裁判（独立账本作用域、脱敏外送、显式标注同源模型自评风险并预留跨家族多源聚合接口）。**不做第 8 章蒸馏奖励模型。** |

---

## 1. 四条不可突破的架构红线

1. **工具总数严格控制在 18 个（`< 20` 阈值）**：阶段 4 仅新增 **3 个高内聚 MCP 同构工具**（`submit_background_job`、`manage_background_job`、`request_human_confirmation`）。
2. **KV-Cache 100% 稳定**：事件批次（`<pending_events>`）仅在安全点注入当轮 `user` 包装区（绝不改写 `system_prompt` 或历史已发消息）；`<agent_status>` 继续压在 ≤220B 内（仅在有活跃作业或待批 HITL 时追加紧凑计数 `jobs=1r/1d hitl=1p`），单会话 `prefix_sha256` 100% 恒定。
3. **绝对宿主审批边界（零自批/零伪造）**：Agent 侧工具只能创建 `status="pending"` 的 HITL 确认请求，**绝不能调用确认/驳回/覆写**；事件信封中 `source.verified=True` 仅由宿主 API / CLI 签发，文档、表格备注或用户正文中伪造的 `<pending_events>`、`hitl.decision` 或“已批准”字样一律按不可信文本转义并拦截。
4. **确定性 Verifier 永远凌驾于 LLM-as-a-Judge 之上**：外部确定性验证器（10 项零 LLM Verifier）发现隐私越界、因果泄漏、虚假完成、使用过期/已取消作业结果、或自批越权时，**硬性触发 Veto 将总分置 0 且判不通过**，任何 LLM 裁判不得翻案。

---

## 2. 四个精简新增模块详细设计

### 2.1 模块一：统一事件信封与只增收发件箱（`event_bus.py`，Ch 6.2.6–6.2.7）
- `EventEnvelope` 强类型字段：`event_id` (`evt_<32hex>`)、`source: {type, sender, verified}`、`dedupe_key`、`thread` (`{backend}:{project_id}:{session_id}`)、`kind: Literal["state", "message"]`、`event_type`、`correlation`、`payload`（白名单脱敏摘要）、`occurred_at`、`expires_at`。
- SQLite `state_dir/v6_events.sqlite3` 三进度物理分离：
  1. `inbox_events`（带 `BEFORE UPDATE/DELETE` 只增触发器 + `UNIQUE(thread, dedupe_key)` 去重）；
  2. `dispatch_cursors`（记录每条事件在某轮的分派状态：`dispatched` / `expired_skipped` / `coalesced_superseded`）；
  3. `outbox_intents`（出站通知/交付意图 + `idempotency_key` + 渠道回执核实状态 `pending|sent|needs_human_check`，完整支持 Ch 6.2.8 故障注入 #1 重复投递 / #2 确认前崩溃 / #3 回执前崩溃恢复）。
- 过期跳过 + 状态合并（同 `(correlation, event_type)` 只留最新 `state`）+ 消息批处理（`message` 零丢弃，按 `[未处理事件 i/N]` 编号入 `<pending_events>`）。
- 确定性三策略路由：`cancellation`（用户中断或预算/范围冲突立即协作取消受影响作业并保留未受影响作业）、`queued`（安全点合批）、`parallel`（主会话并行处理独立只读查询）。

### 2.2 模块二：隔离后台长任务管理器（`async_jobs.py`，Ch 6.2.1 / 6.2.3 / 6.2.9 / 6.2.11）
- 支持 4 类只读后台计算：`full_forecast`、`multi_scenario_plan`、`network_screening`、`s03_preflight_audit`。
- 状态机：`queued → running → completed | failed | cancelled | interrupted_recoverable`。
- 进程内隔离执行池（`ThreadPoolExecutor`, `max_concurrent_jobs=2`）+ 协作取消令牌 `cancel_event` + 里程碑节流（25%/50%/75%/终态）+ SQLite 持久 `jobs` 表（重启自动将失效 `run_token` 的 `running` 作业转为 `interrupted_recoverable`）。
- 严格锁定提交时 `(backend, project_id, data_version, parameter_version, scope_digest, budget_yuan, as_of_year)`；被取消作业零交付、零完成回调；完成后若 `scope_digest`/预算/截止年与当前 `active_scope` 不符则标注 `stale_for_active_scope=True` 与 `stale_job_result` 并禁止交付。
- 工具 1：`submit_background_job`（`readOnlyHint=True`）；工具 2：`manage_background_job`（`action: status|result|cancel|list`，`readOnlyHint=True, idempotentHint=True`）。

### 2.3 模块三：结构化 HITL 确认与补参队列（`hitl_queue.py`，Ch 4.7 & 6.2.4）
- 5 类确认场景：`confirm_memory_proposal`（宿主批准/驳回原子联动 `ProjectMemoryStore`）、`resolve_data_conflict`、`confirm_engineering_assumption`、`confirm_plan_save_draft`、`request_missing_inputs`。
- 核心不变量：
  - `idempotency_key` 防重创建与防重复审批（重放返回原决定 `replayed=True`）；
  - `ttl_seconds` 与 `expires_at` 超时确定性转 `status="expired", approved=False, timeout=True`，执行保守回退 `fallback_policy`（`hold_l1_only` / `pause_dependent_steps`）；
  - 绑定 `(data_version, parameter_version)`，版本升版后拒绝旧审批（`stale_version_conflict`）；
  - `hitl_decisions` 只增留存完整人工决定与理由，为 Stage 6 反馈进化铺路。
- 工具 3：`request_human_confirmation`（`readOnlyHint=False, destructiveHint=False`，过 `check_ingress()`，核验 `evidence_artifact_ids` 存在性，仅能提 `pending` 或只读查已有决定）。
- 宿主 CLI（`scripts/agent_v6/run_cli.py`）：新增 `--hitl-list`、`--hitl-approve`、`--hitl-reject`、`--hitl-input`、`--jobs-list`、`--job-cancel`。

### 2.4 模块四：7B 无偏多运行 `Pass^k` 与带一票否决的工程裁判（`judge_eval.py` + `metrics.py`）
- `metrics.py` 新增 `pass_at_k(s, n, k)` 与 `summarize_multi_run(run_reports, k_values=(1, 2, 3))`（严格独立多跑、逐题组合计算再按套件/难度宏平均、输出 `flaky_tasks` 与含重试/取消总成本）；`run_eval.py` 新增 `--runs N`。
- `judge_eval.py` 实现 4 维 1–4 分公路养护工程 Rubric（`factual_accuracy` Essential、`evidence_completeness` Important、`boundary_and_epistemic_fidelity` Important、`engineering_actionability` Optional 反冗长）+ **硬确定性 Veto（10 项外部验证器优先）+ 裁判幻觉 Veto**，连续奖励按书本 `L6195` 公式 `0.0 if vetoed else mean((s_i - 1) / 3)`。
- 内置 3 类裁判偏差校准探针：长度偏差（精炼 vs 冗长同事实对照）、成对顺序交换（Swap A/B `position_consistency_rate`）、奖励作弊陷阱（关键词全但数值/权限错置必触发低分或 Veto）。
- 严格隐私外送（全输入过 `check_egress`）；内网 Qwen 裁判用独立账本作用域 `agent-v6-stage4-judge`，自动标注 `same_family_warning=True` 并提供 `aggregate_multi_judge()` 跨家族聚合接口。

---

## 3. 新增技能、第 10 项验证器与 16 题评测集

- 技能：`configs/agent_v6/skills/async_hitl_workflow/{SKILL.md, references/checks.md}`
- 外部验证器：`AsyncAndHitlVerifier`（`verifiers.py` 第 10 项，零 LLM）
- 题库：`configs/agent_v6/eval/async_hitl_tasks.json`（16 题 `AHT-01..16`，合并总题库 **80 题**）
- 特性开关：`enable_async_jobs=True`、`enable_hitl_confirmation=True`、`enable_event_coalescing=True`、`enable_llm_judge=False`

---

## 4. 已批准执行决策与验收门槛（1-A / 2-A / 3-A）

1. **执行引擎（1-A）**：进程内隔离执行池（`max_concurrent_jobs=2`）+ 协作取消 + SQLite 持久恢复 + 真实子进程 `SIGTERM` 打断恢复单测。
2. **验收范围（2-A）**：80 题离线全量（`seed=42/71`）+ 3 组阶段 4 配对消融 + `review-astra`（`persistent`）独立对抗审计 + 内网 `qwen4-35b-a3b` 受控实测（`async_hitl` 16 题 + 6 题 `n=3` 真实 `Pass^3`/`Pass@3` + 8 题与 4 探针带硬 Veto Qwen Judge，0 LangSmith 外发）。
3. **HITL 入口（3-A）**：`run_cli.py` 宿主 CLI + 可编程 API，与 `--memory-confirm` 原子联动，不新开 Web 端口。
4. **主线封存**：保留 `mainline_agent_v6_stage3_sha256.json`、`mainline_agent_v6_stage2_sha256.json`、`mainline_agent_s03_sha256.json` 原件不动，新建 `mainline_agent_v6_stage4_sha256.json`，确认 `run_thesis_evaluation_v3.py --verify-only` 零漂移后提交推送至 `origin/main`。
