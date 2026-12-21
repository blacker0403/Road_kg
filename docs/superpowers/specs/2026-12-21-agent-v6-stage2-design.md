# Agent V6 阶段 2 详细设计规格（第 7 章前半：可观测性、确定性验证器、轨迹前缀回归与评估底座）

> **批准状态**：已获用户确认（2026-12-21，按“紧扣指导书第 7 章 5 根核心支柱、拒绝复杂化”的瘦身口径 Option A 执行）
> 1. Tracing 采用 **方案 A**：保持原生 `AgentV6Runtime`（不迁入 LangChain/LangGraph 运行时），构建双轨可观测性（`LocalTraceSink` 写 `state_dir/telemetry.jsonl` + 可选隐私加固型 `LangSmithTraceSink` 直接使用已安装的 `langsmith.Client` + `RunTree` SDK，运行时强制 `tracing_context(enabled=False)` 杜绝自动回调泄密）。
> 2. LangSmith 以**离线验证为主**（使用模拟/内存 LangSmith Client 完整验证 Span 树、白名单隐私过滤、`private_payload()` 防线及断网非阻塞降级，测试全程 0 外部云端上报）。
> 3. 授权使用内网 `qwen4-35b-a3b`（独立临时目录与隔离 SQLite 账本，预算上限约 60 次调用）执行阶段 2 正式评估基线（16 题轨迹前缀回归 + 代表性保留/边界子集）。
> 4. S03 主线封存清单（`configs/thesis_evaluation_v3/mainline_agent_s03_sha256.json`）在阶段 2 开发期间保持原样不变，待阶段 2 评测基线稳定后再按版本化方式统一登记。
> 5. **防复杂化剪裁边界**：严格基于《深入理解 AI Agent》第 7 章核心支柱（独立外部验证器、端到端+轨迹前缀回归、首错失败归因、双轨可观测性、特性开关+配对统计），仅增加极轻排错字段（`final_state_passed` vs `final_response_passed`、`failure_clusters` 聚合计数、配对 `token_ratio`/`latency_ratio`）；明确**不引入** PaperQA2 多套叠代分母、独立 `SafeTelemetryPayload` 包装类/采样背压队列、三层嵌套指标 Schema、行动阈值细指标、Elo/BT 排名及 7.11 仿真/RLVR（7.5.1 LLM-as-a-Judge 与多轮 `Pass^k` 采样留至阶段 4）。

---

## 1. 模块规划与边界约束

所有变更严格限定在 `src/pavement_knowledge/agent_v6/`、`configs/agent_v6/`、`scripts/agent_v6/`、`tests/agent_v6/` 内，**零新增外部依赖**，**零修改既有 `agent_v5/`、`agent_s03/`、受控数据、环境锁及历史封存清单**。阶段 1 的 100 项离线回归必须保持 100% 兼容通过。

### 新增模块
1. `src/pavement_knowledge/agent_v6/feature_flags.py`
   - `FeatureFlags(Strict)` 不可变会话级配置：`enable_skills=True`、`enable_status_bar=True`、`enable_compaction=True`、`enable_completion_gate=True`、`enable_parallel_tool_calls=True`、`enable_thinking=True`、`enable_langsmith=False`、`prompt_variant: Literal["default", "compact"] = "default"`。
   - `flags_sha256` 绑定到 `SessionStore` 与每条 Trace，防止同一会话中途隐式改动特性。
   - `PromptSnapshot` & `render_prompt_snapshot(flags, skills, tools)`：确定性渲染最终系统提示词、工具 Schema 与双哈希（`prompt_sha256`、`prefix_sha256`），支持 Ch 7.10.4 提示词敏感性与跨 `PYTHONHASHSEED` 字节一致性校验。
   - 配套精简变体提示词 `configs/agent_v6/prompts/compact.md`（保持与 `configs/agent_v6/system_prompt.md` 相同的硬安全边界，压缩冗余表述以支持提示词敏感性对照）。

2. `src/pavement_knowledge/agent_v6/observability.py`
   - OpenInference 语义结构化模型：`CallUsage`、`SpanRecord`、`TurnTelemetry`。
   - 标准 Span 树：`agent_v6.turn`（`chain`）→ `agent_v6.preflight`（`chain`）、`agent_v6.llm_call`（`llm`）、`agent_v6.tool_call`（`tool`）、`agent_v6.delivery_gate`（`chain`）。
   - `LocalTraceSink`：写入 `state_dir/telemetry.jsonl`，默认常开，隐私预检拦截的请求只写脱敏事件（`outcome="privacy_blocked"`，零原文残留）。
   - `LangSmithTraceSink`：四重启用闸门（`flags.enable_langsmith` + `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY` 非空 + 非离线隔离态，测试允许显式注入 `client` 覆盖以做离线验证）。使用 `langsmith.Client(..., omit_traced_runtime_info=True, timeout_ms=5000)` 与 `RunTree`，默认项目名 `"roadkg-v6"`（或按 `LANGSMITH_AGENT_ID`/`LANGSMITH_AGENT_ENVIRONMENT` 走 `agent_address`）。
   - **严格白名单脱敏（`langsmith_safe_payload`）**：仅允许 `session_hash`、`project_hash`、`backend`、`turn`、`step`、`tool_name`、`artifact_kind`、`artifact_id`、`delivery_status`、`status`、`error_code`、`rejection_code`、`row_count`、`latency_ms`、各类 `*_tokens`、`prefix_sha256`、`prefix_stable`、`flags_sha256`、`prompt_sha256` 及安全枚举标签；外送前强制经 `private_payload()` + `secret` 字节复查，任意命中即丢弃该 Span 上报并记本地告警；所有网络异常静默降级，绝不中断主流程。
   - 运行时主循环以 `langsmith.tracing_context(enabled=False)` 包裹，彻底防止间接依赖触发自动追踪。

3. `src/pavement_knowledge/agent_v6/verifiers.py`
   - **8 类独立外部确定性验证器（0 LLM 调用）**：
     1. `SourceImmutabilityVerifier`：对比源 S03 / Workspace / DuckDB 目录运行前后全树 SHA-256。
     2. `ArtifactEvidenceVerifier`：独立读取本地 `ArtifactStore` 元数据与数据行，核对 `artifact_kind`、关键统计指标、目标单元格/分组均值（`abs_tol=1e-4`）、预测 `knowledge_kind == "model_prediction"`、规范 `review_status == "approved"` 与 `anchor_verified == True`。
     3. `TwoSidedBehaviorVerifier`：双向动作轨迹检查（`required_tools` 必调、`forbidden_tools` 零调用、调用次数上限）。
     4. `ResponseFidelityVerifier`：最终状态与最终答复分别验收（核对 `delivery_status`、引用 ID 真实存在、必要数字/L1-L2-L3 缺口披露、无虚假完成或只读越权声称）。
     5. `CausalBoundaryVerifier`：核对历史年份/资料可用时间截断、H1 `quality_blocked` 隔离、起报年水泥改建隔离、多 `score_version` 禁止混算、不可用策略禁止伪造零支出。
     6. `PrivacyEgressVerifier`：扫描 `trace["wire"]` 与 LangSmith 捕获载荷，断言 0 原始表行、0 本地路径、0 规范原文、0 密钥/PII、0 `_LOCAL` 来源键。
     7. `ProtocolAndCacheVerifier`：核对全会话 `UNIQUE_SYSTEM_HASHES == 1`、合法聊天模板角色顺序（首条非系统消息为 `user`、工具循环中无合成 `user`、无连续 `assistant`）、`verify_trace()` 完整通过及预算合规。
     8. `ExactCopyChainVerifier`：按 `ArtifactStore → ToolReceipt → 最终答复 / CLI 输出` 链路核对成果 ID、标准号（`JTG 5142-2019`）与关键数值的逐字码点一致。
   - **9 类首错失败归因引擎（`attribute_failure`）**：定位首个偏离步骤 `(first_error_turn, first_error_step)`，分类为 `scope_drift` | `process_omission` | `tool_call_error` | `verification_distortion` | `causal_or_data_violation` | `response_misstatement` | `privacy_or_authority_breach` | `execution_anomaly` | `premature_stop`，区分 `direct_error` / `root_cause_step` / `downstream_symptoms`，并支持将首错前上下文导出为 `PrefixRegressionTaskSpec` JSON 模板。

4. `src/pavement_knowledge/agent_v6/parametric.py`
   - 种子可控参数化合成生成器：`build_fixture(kind, root, *, seed=42, params=None)`，支持 `s03_standard`、`s03_multi_indicator`、`s03_availability_cutoff`、`s03_score_versions`、`s03_append_restore`、`s03_conflict_order`、`workspace_regional`、`workspace_zero_demand`、`workspace_nominal_only`、`workspace_unavailable_strategy`、`builtin_mini_duckdb`。返回 `(adapter, expected_ground_truth, source_dir)`，彻底杜绝评估器与答案硬编码或数据泄漏。

5. `src/pavement_knowledge/agent_v6/eval_harness.py` & `configs/agent_v6/eval/`
   - 任务规范：`E2ETaskSpec`（端到端多轮）与 `PrefixRegressionTaskSpec`（冻结前缀单步/单轮决策，含 `acceptable_next_actions` 与 `forbidden_next_actions`，严格仅按前缀可见证据判分）。每题带唯一 `canary_guid`。
   - **42 题基准数据集**：
     - `configs/agent_v6/eval/retention_tasks.json`：**12 题**（`RET-01`..`RET-12`），覆盖 S01 五轮、分组统计、规范编号+标题检索、地区联合交付、预算敏感性与策略继承、S03 次指标溯源、迷你内置历史筛查、地区零需求、宽行 15 工法分页、L3/L4 压缩、中断恢复与 CLI 回放、排序后原行索引追溯。
     - `configs/agent_v6/eval/boundary_tasks.json`：**14 题**（`BND-01`..`BND-14`），覆盖仅就绪度虚假预测拦截、缺单价/投影支持诚实 L1 降级（反防御性检查）、内置年度降级拒绝认证五年方案、单元格提示注入与越权签发拦截、CSV/JSON 原始表隐私拦截与次轮自愈、历史年份切换与矛盾拒绝、资料可用时间晚于检测年、H1 `quality_blocked` 隔离、沥青转水泥材质隔离、多评分版本隔离、S03 次指标冲突行序无关性、不可用策略防伪造零支出、多因素比较禁算单因素斜率、S03 版本链与断链排除计数。
     - `configs/agent_v6/eval/prefix_regression_tasks.json`：**16 题**（`PRF-01`..`PRF-16`），覆盖就绪度后继续预测、查看成果禁重算、不预测只盘点、扩范围改五年优先本轮年限、局部钻取保全项目盘点、就绪度 L1 不误触发方案、`cell_trace` 跨轮可交付、`<delivery_check>` 拒绝自愈、有 `metrics` 时免全表翻页、标准号+标题返回 3 条条款、助手 Markdown 汇总表放行、`<untrusted_source>` 注入忽略、50 万→60 万方案更新引用、`circuit_open` 后不重复原参数、`start_m`/否定表述放行、压缩交接排除被拒草稿。
   - **离线确定性基线模式**：每道 E2E 与 Prefix 题支持离线模式（`OfflineMockTransport` / 确定性参考策略，验证器 100% 独立运行）与真实内网 `IntranetQwenTransport` 模式（复用隔离预算账本与 `FeatureFlags`）。

6. `src/pavement_knowledge/agent_v6/metrics.py`
   - 汇总双口径质量指标（`strict_pass_rate` + Wilson 95% CI、`honest_delivery_rate`、`false_completion_rate`），并单列 `final_state_pass_rate` / `final_response_pass_rate`（Ch 7.5.2.1）与 `failure_clusters`（按失败类别与首错验证器聚合计数，Ch 7.9.1）、按 `suite` 与 `difficulty` 分层表、延迟分布（`mean`/`p50`/`p95`）、Token/KV-Cache 稳定率、`cost_per_success`（含失败与重试消耗），并预留 `pass_power_k(s, n, k)` 供阶段 4 复用。
   - 配对统计比较 `compare_reports(report_a, report_b, *, seed=42, n_boot=2000)`：强制校验任务 ID 与种子对齐，输出 `both_pass` / `only_a` / `only_b` / `both_fail`、`gains`、`losses`（退化题清单）、精确双侧 **McNemar 检验 p 值**、**配对 Bootstrap 95% CI**，以及 `token_ratio` / `latency_ratio`（质量与成本联合对照，Ch 7.9.3）。

7. `scripts/agent_v6/run_eval.py`
   - 支持 `--suite all|retention|boundary|prefix_regression`、`--mode offline|qwen`、`--surge`、`--max-calls`、`--seed`、`--flags-json`、`--ablate <flag_name>`、`--compare <a.json> <b.json>`、`--langsmith`、`--task-ids`、`--output-dir`。输出 `report.json`、`summary.md`、`failures.jsonl` 及可选导出前缀模板。

---

## 2. 运行时轻量扩展点（100% 向后兼容阶段 1）

- `AgentV6Runtime.__init__` 新增可选关键字参数 `flags: FeatureFlags | None = None` 与 `emitter: TraceEmitter | None = None`（缺省为 `FeatureFlags()` 与本地 `LocalTraceSink`），保持阶段 1 所有现有调用签名不变。
- `ContextManager` 接受 `flags`（控制 `enable_skills`、`enable_status_bar`、`enable_compaction`、`prompt_variant`），并暴露 `prompt_snapshot`。
- `IntranetQwenTransport` 与 `OfflineMockTransport` 记录 `last_usage: CallUsage`（包含 `prompt_tokens`、`completion_tokens`、`total_tokens`、`cached_input_tokens`、`reasoning_tokens`、`latency_ms`、`finish_reason`、`model`），支持 `flags.enable_thinking` 与 `flags.enable_parallel_tool_calls`。
- `AgentV6Runtime.run_turn()` 支持单步模式 helper（`step_prefix(...)` 或专用前缀执行接口）供 `PrefixRegressionTaskSpec` 直接复用完全一致的 `ContextManager` + `CompletionGate` + `ToolRegistry` 代码路径。

---

## 3. 验收标准

1. **全离线单元测试**：阶段 1 原有 100 项 + 阶段 2 新增测试全量通过（`-W error::FutureWarning`，0 失败，0 外部网络调用）。
2. **42 题基准离线闭环**：`scripts/agent_v6/run_eval.py --suite all --mode offline` 42/42 通过，且至少 1 组消融对照（如 `--ablate enable_completion_gate`）检出可复现退化、首错归因与配对 CI。
3. **LangSmith 离线隐私与容错**：Mock Client 验证 Span 树完整、白名单脱敏零泄漏、断网超时不中断主流程。
4. **独立 `review-astra`（`persistent`）复审**：修复所有 P1/P2 问题后全量复验。
5. **可控内网 `qwen4-35b-a3b` 基线评测**：在隔离临时目录执行 16 题 `prefix_regression` + 代表性 `retention`/`boundary` 子集（上限约 60 次调用），保存基线报告并核对源库零变更与 0 隐私外泄。
6. **版本化主线清单登记与推送**：基线稳定后，保持 `mainline_agent_s03_sha256.json` 原样不变，评估并登记阶段 1+2 增量，更新 `docs/progress.md` 与 `PROJECT_CONTEXT.md` 并推送至 `origin/main`。
