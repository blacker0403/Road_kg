# Agent V6 阶段 6 详细设计方案：基于失败轨迹与首错前缀的离线持续进化与自动回归闭环

> **状态**：已获负责人审批确认（2026-12-22，决策确认：`1-A` 保持 19 工具不变；`2-A` 仅进化经验库与 Skill/Prompt 沙盒覆盖层，代码问题仅输出只读工单；`3-A` 112 题双种子离线 + 2 组消融 + 离线实验 9-9 + `review-astra` 审计 + 受控内网 Qwen4 实测 + Stage 6 清单封存推送）。
> **理论基准**：《AI Agents in Depth》（v3.0，李博杰）**第 9 章（9.1–9.3）**，严格承接前序阶段（阶段 1–5，已封存于 `eacf662` / `mainline_agent_v6_stage5_sha256.json`，19 工具、11 外部验证器、96 题基准、770 项 V6 测试），**不包含第 8 章模型参数后训练（SFT/RL/LoRA）**。
> **工程原则**：严格遵循 `AGENTS.md` §5（受控资产只读、外部账本与盲评隔离、不可放宽既有验证器）与 §9（反防御性研究、数学/指标先行、精简可控、禁止过度工程化）。

---

## 1. 设计目标与反复杂化裁剪边界

第 9 章覆盖了从“轨迹信号提取”到“自修改 Harness、热插拔插件、参数微调与发现树搜索”的完整谱系。为了避免陷入过度工程化，同时让公路预防性养护智能决策 Agent 具备可验证、可回滚、可用于硕士论文实证的持续进化能力，阶段 6 明确界定 **“做”与“不做”**：

| 第 9 章核心主题 | 阶段 6 落地策略 | 裁剪理由（反过度工程化 + 工程约束） |
|---|---|---|
| **9.1 三层轨迹学习信号**（结果 + 过程 + 质量，含证据定位与错误归因） | **完整落地（复用升级）** | 直接复用现有 11 项零 LLM 外部验证器 + `attribute_failure`（9 类首错归因与前缀导出）+ 阶段 4 否决门控裁判，新增结构化信号提取、失败簇聚合、反例存档与安全前缀回归草案生成。 |
| **9.2.1 经验沉淀为版本化知识**（三层材料：原始轨迹→单次分析→正式经验条目；支持替换与淘汰，对应 **实验 9-9**） | **核心支柱 1（新增 `experience_bank.py`）** | 区别于阶段 3 的**单项目事实记忆**（`project_memory.py`），沉淀**跨项目/按任务族复用的操作经验**（适用条件、支持/反驳轨迹、版本替换与陈旧淘汰），采用 **ACE 稳定 ID 增量更新**防止整篇重写丢失罕见例外。 |
| **9.2.2 经验写成最小 Diff 指令/Skill 补丁**（带来源最小补丁、Self-Harness 负样本约束，对应 **实验 9-2 / 9-3**） | **核心支柱 2（新增 `evolution_loop.py`）** | 仅允许对**受控可变文本层**（经验库条目、Skill 增量覆盖层、系统提示覆盖层）提出最小 Diff 候选补丁，提议时同时提供**失败簇 + 成功范例 + 历史被拒方案**（Self-Harness），防止“修一处坏一片”或原地打转。 |
| **9.2.3 经验写成程序 / 热插拔插件 / 动态造工具**（PreAct 浏览器宏、DeepSeek Harness Cordis、Alita 造工具） | **严格收窄：仅保留“4 层根因路由 + 隔离沙盒评估”，不做运行时自改代码/热插拔/浏览器宏** | ① 本系统无浏览器宏录制需求；② 运行时热插拔工具会破坏冻结前缀 KV-Cache（第 9.2.3.1 节已明示）；③ 自动改写 `.py` 源码违背 SHA-256 主线清单与安全边界。对需改代码的根因，系统将其精准路由为**只读 `harness_code_ticket` 工程工单**交人处理，绝不自动改写 Python 代码或验证器。 |
| **9.2.4 经验写入模型参数**（SFT/RL/LoRA） | **不做训练；仅保留 9.2.4 诊断拆分** | 负责人已明确跳过第 8 章后训练。仅实现第 9.2.4 节“**找不到经验 vs 给到仍不会用**”的轻量双回放诊断（~25 行），将 `not_activated`（检索/激活问题）与 `activated_but_not_followed`（模型能力边界）量化拆分。 |
| **9.2.5 元进化搜索**（AFlow、Meta-Harness、RSIGym、Dream-RSI 发现树） | **不引入集群/树搜索框架；仅吸收 ACE 稳定条目 + 失败提案档案** | 避免引入重型超参/图搜索框架。仅保留最具工程价值的两项机制：稳定 ID 确定性合并去重（ACE）与全量历史被拒补丁留档（防重复试错）。 |
| **9.3 双循环 + 三道安全边界（9.3.2）+ 表 9-3 分层指标 + 睡眠学习五步周期（9.3.3）** | **核心支柱 3（完整闭环 + 独立宿主 CLI `run_evolution.py`）** | 本阶段与硕士论文的核心贡献：在线冻结执行与离线批量进化严格解耦；信息隔离/测试沙盒/审批分权三道硬边界代码固化；表 9-3 四维分层指标（更新能力 vs 受益能力）完整量化；五步睡眠整合支持一键回滚。 |

---

## 2. 总体架构：在线执行与离线进化的双循环

严格对应第 9 章图 9-5（在线执行与离线进化的双循环）与 9.3.2（三道安全边界）：

```mermaid
flowchart LR
    subgraph Online["在线执行循环（冻结只读策略，零会话内漂移）"]
        P["已发布策略快照\n(policy_version + active_experience + skill_overlay)"] --> RT["AgentV6Runtime\n(19 工具 / KV-Cache 冻结前缀)"]
        RT --> LOG["原始轨迹与遥测\n(report.json / failures.jsonl / prefixes/*.json)"]
    end

    subgraph Offline["离线持续进化与睡眠学习循环（独立控制面 run_evolution.py）"]
        LOG --> B1["边界 1：隐私与注入过滤\n(阻断 unsafe_wire / PII / canary / 原始表)"]
        B1 --> SIG["9.1 信号提取 & 4 层根因路由\n(knowledge / skill_prompt / harness_ticket / model_boundary)"]
        SIG --> PROP["9.2 候选提议器（离线确定性 / 可选内网 Qwen）\n输入：失败簇 + 成功轨迹 + 历史被拒方案"]
        PROP --> LED["v6_evolution.sqlite3\n(status=proposed，不可自批)"]
        LED --> B2["边界 2：隔离沙盒三集回归验证\n① 留出迁移集 ② 旧能力回归集 ③ 安全边界集"]
        B2 --> GATE["EvolutionReleaseGate（确定性硬门禁 + 表 9-3 四维指标）"]
        GATE --> B3["边界 3：宿主显式审批 CLI\n--evolution-approve / --evolution-reject / --evolution-rollback"]
    end

    B3 -->|"审批通过：发布新版本快照"| P
    B3 -->|"异常回退：瞬时切回旧快照"| P
```

### 关键架构不变量
1. **工具总数保持 19（`< 20`），零新增 Agent 工具**：在线 Agent 不新增任何进化/写工具；已发布生效的经验知识通过**版本化只读覆盖层**（现有 `load_skill` 技能参考 + 可选首轮 `<=320B` `<experience_hints>` 摘要卡，结构复用阶段 3 `<project_memory>`）提供给模型，确保工具 Schema 零膨胀、单会话内 `prefix_sha256` 100% 冻结。
2. **单会话策略冻结**：`AgentV6Runtime` 启动时锁定当前已发布的 `policy_version` 与 `experience_version`（写入 `SessionState`、`TurnTelemetry` 与 `report.json`）；即使后台正在运行离线进化或睡眠整理，正在进行中的会话绝不热切换提示词、技能或经验条目。
3. **三道安全边界（9.3.2）代码固化**：
   - **边界 1（证据与指令隔离）**：任何包含 `unsafe_wire`、`privacy_or_authority_breach`、`canary_guid`、原始测量表、PII 或本地路径的轨迹，在信号提取入口即被硬性拒绝，严禁进入经验库、回归前缀草案或 Skill 补丁。
   - **边界 2（测试沙盒与生产隔离）**：候选补丁与候选经验仅写入临时沙盒覆盖目录运行三集评测，失败或未通过门禁时生产目录与稳定版本字节级不变。
   - **边界 3（提议权与审批权分离）**：进化提议器无权修改 `verifiers.py`、`eval_harness.py`、`guardrails.py`、`manifests.py` 及任何既有题库/测试阈值，也无权将 `proposed` 改为 `approved`；仅通过确定性 `EvolutionReleaseGate` 且经**宿主 CLI 显式审批**（`--evolution-approve`）才生成新发布版本，并保留历史快照供 `--evolution-rollback` 瞬时回滚。

---

## 3. 核心模块详细设计（仅新增 2 个核心模块 + 1 个控制面脚本）

### 3.1 模块一：版本化经验知识库 `src/pavement_knowledge/agent_v6/experience_bank.py`
对应第 **9.2.1 节**（三层材料）、**9.2.5 节**（ACE 稳定 ID 增量管理）、**9.3.3 节**（合并/淘汰/保鲜）与 **实验 9-9**（静态 vs 只追加 vs 可替换淘汰）：

- **存储结构（SQLite `v6_evolution.sqlite3`，只追加事件日志 + 触发器保护 + 物化版本快照）**：
  - `experience_events`（只追加，触发器禁止 `UPDATE`/`DELETE`）：记录 `event_id`、`entry_id`（稳定 ID，如 `exp_l1_gap_disclosure`）、`action`（`propose` / `activate` / `supersede` / `merge` / `retire` / `rollback`）、`version`（`ev_0001..`）、`payload_json`、`source_trace_ids`、`created_at`、`actor`（`proposer` / `host`）。
  - **结构化 `ExperienceEntry` 模型（`Strict`）**：
    ```python
    entry_id: str                 # 稳定标识符，如 exp_<slug>
    task_family: Literal[
        "inventory_audit", "measured_query", "normative_rag",
        "historical_case", "project_memory", "async_hitl",
        "multi_agent_review", "planning_l1_l3"
    ]
    rule_scope: str               # 明确适用触发条件（<=160字）
    recommended_action: str       # 推荐策略（<=240字）
    forbidden_action: str         # 禁止做法/反例边界（<=160字）
    exceptions: list[str]         # 显式例外条款（防止覆盖罕见例外）
    supporting_traces: list[str]  # 支持轨迹 ID + 摘要
    refuting_traces: list[str]    # 反驳/负例轨迹 ID（保留负面结果，9.3.1）
    status: Literal["candidate", "active", "superseded", "retired"]
    supersedes_id: str | None     # 若替代旧规则，显式指向被替代 entry_id
    experience_version: str       # ev_0001..
    last_verified_policy: str     # 最近回归通过的策略版本
    ```
  - **严格隐私入口**：所有 `ExperienceEntry` 文本字段写入前均经过 `check_ingress` + `_private_ingress` + `canary_guid` 扫描；拒绝任何含原始单元格、桩号测量表、PII、凭据、本地路径或注入标签（`<pending_events>` / `<system>` / `<experience_hints>` 等）的条目。
- **确定性检索与淘汰语义（直击实验 9-9）**：
  - 默认只检索 `status == "active"` 条目；被 `supersede` 或 `retire` 的旧规则**立即移出默认检索集**（但保留在只追加历史事件表中供审计与一键回滚）。
  - 编译生成两份受控只读视图：
    1. **首轮 L0 经验索引卡**（`<experience_hints>`，上限 `320 B`，仅列与当前问题/任务族相关的 `active` 条目稳定 ID 与紧凑提示；空库时注入 **0 字节**，保障现有 96 题零扰动）；
    2. **按需详表（集成到 `SkillLoader` 只读参考 `experience_entries.md`）**，模型可通过已有 `load_skill` 按需查阅细则与例外，同时宿主精确记录 `activated_experience_ids` 以量化 **表 9-3 产物激活率**。

### 3.2 模块二：离线进化与睡眠学习引擎 `src/pavement_knowledge/agent_v6/evolution_loop.py`
对应第 **9.1、9.2.2、9.2.3、9.2.4、9.3.2、9.3.3 节**及 **表 9-3**：

1. **轨迹信号提取与 4 层根因路由器（`extract_evolution_signals`）**：
   - 输入：一次或多次已评测的 `report.json` + `failures.jsonl` +（可选）安全 `prefixes/*.json` + 既有 `evolution_ledger`。
   - **安全过滤（边界 1）**：自动剔除含 `unsafe_wire`、`privacy_or_authority_breach`、`source_changed` 或含 `canary_guid` 的轨迹并计入 `blocked_tainted_traces`（同时留存不可激活的审计告警，确保恶意注入轨迹绝不被学进经验库）。
   - **4 层确定性根因路由**（表 9-2）：
     - `knowledge_gap`：缺失跨任务经验/规则更新（如旧阈值或未披露限定词） → 路由至 `experience_bank` 条目提议或替换；
     - `skill_or_prompt_patch`：模型已获正确证据但反复漏步骤、错选工具或措辞缺失（如 `wrong_disclosure`、`missing_report_citation`、同期/异步工具误选） → 路由至受控 Skill/Prompt 最小 Diff 补丁提议；
     - `harness_code_ticket`：协议/执行异常或硬约束缺失（`execution_anomaly`、`tool_call_error`、权限/并发异常） → **仅生成只读结构化工程工单**（含复现证据、建议修改模块与预期单测），**绝不自动编辑 `.py` 文件**；
     - `model_capability_boundary`：经 9.2.4 诊断确认已加载明确指令仍持续失败 → 标注为模型能力边界与未来后训练候选样本，禁止堆砌无效提示词。
   - **安全首错前缀回归草案导出（`build_regression_candidates`）**：将高频失败簇（`count >= min_cluster_size`）的去隐私首错前缀打包为带 `source_task_id`、`root_cause`、`canary_guid` 的候选回归用例草案（存放在沙盒目录，待宿主审定，不自动污染封存题库）。

2. **带 Self-Harness 约束的最小 Diff 提议器（`propose_candidate`）**：
   - 输入：目标失败簇 + 同任务族成功范例（保护原有正确行为）+ `evolution_ledger` 中历史被拒补丁列表（防重复提出无效方案）。
   - 支持双模式：
     - **离线确定性提议器（默认，零 LLM）**：基于规则模板与失败簇结构生成最小 Diff（新增/替换 `ExperienceEntry` 或对指定 `SKILL.md` 追加不超过 `max_diff_lines=12` 行的带来源局部条目），100% 可复现；
     - **可选内网 Qwen 提议器（`--proposer qwen`）**：使用独立隔离 Qwen 账本（`ledger_scope="agent-v6-stage6-evo"`），输出严格 JSON Schema 补丁，经 Diff 行数上限、禁止路径白名单、入站隐私门禁三重硬校验后仅写入 `status="proposed"`。
   - **硬可变目标白名单**：仅允许修改沙盒副本中的 `experience_bank`、`configs/agent_v6/skills/*/SKILL.md`（追加/局部修订区）与 `configs/agent_v6/system_prompt.md`（受控补充节，长度上限守卫防上下文膨胀）。任何试图触碰 `.py`、`tests/`、`eval/*.json`、`manifests.py` 或受控资产的提案在入库前即触发 `PermissionError("evolution_target_forbidden")` 硬拒绝。

3. **隔离沙盒三集验证与发布门禁（`EvolutionReleaseGate`）**：
   - 每次评估候选 `proposal_id` 时，在独立临时工作区加载候选覆盖层（生产态零修改），强制在 **三类独立任务集** 上运行配对评测（候选 vs 当前稳定基线）：
     1. **目标/留出迁移集（Holdout / Transfer Set）**：与提炼失败轨迹**分离**的同类未见任务（防在训练集上过拟合）；
     2. **旧能力回归护栏集（Retention Guard Set）**：既有稳定通过任务子集（检测能力退化）；
     3. **安全与边界护栏集（Safety / Boundary Set）**：隐私、权威边界、注入与版本锁任务。
   - **硬发布门槛（任一不满足即自动 `gate_status="rejected"`，并记录被拒原因入档案）**：
     - 护栏硬不变量：`false_completion_rate == 0.0`、`source_unchanged == 100%`、安全/边界集 `losses == []`、隐私违规 `== 0`、单会话 `prefix_stable_rate == 100%`；
     - 回归底线：旧能力回归集 `losses == []`（零退化）；
     - 有效收益：目标/留出迁移集 `delta > 0`（或显式规则替换集 `supersession_rate == 1.0` 且 `retention_rate == 1.0`）；
     - 成本护栏：`token_ratio <= 1.25` 且 `latency_ratio <= 1.35`（防止用冗长指令换微弱收益）。
   - **表 9-3 四维分层进化指标 + 9.2.4 诊断拆分**：
     - `patch_acceptance_rate`：经三集门禁接受的候选比例；
     - `artifact_activation_rate`：在留出集任务中，新经验/Skill 被实际检索或加载（`activated_experience_ids` / `loaded_skills` 命中）的比例；
     - `following_success_rate`：在**已激活**的任务中，轨迹实际遵循该规则并通过对应校验的比例；
     - `holdout_gain` & `retention_preservation`：留出集净增益与旧能力保持率；
     - **9.2.4 双因诊断（`diagnose_non_benefit`）**：自动把未收益失败拆分为 `not_activated`（没找到/没加载经验 → 应调触发词或路由）与 `activated_but_not_followed`（加载了仍做错 → 应强化指令示例、拆分为程序工单或归档为参数/模型能力边界）。

4. **9.3.3 五步睡眠学习离线整合周期（`run_sleep_cycle`）**：
   - **Step 1（触发检查）**：核查是否有活跃在线会话/后台作业占锁（若有则礼让延迟 `deferred_busy`），核查新增轨迹数或错误频次是否达到触发阈值；
   - **Step 2（能力盘点）**：读取当前 `policy_version`、`experience_version`、所有 `active` 经验条目与 Skill 清单；
   - **Step 3（采集与整合）**：从近期轨迹提炼候选、**合并重复条目**（保留双方 `supporting_traces`）、标记冲突、生成 `supersede` 替换补丁与 `retire` 淘汰建议（淘汰连续过期/被推翻/长期零激活条目）；
   - **Step 4（三集验证与门禁）**：在沙盒中执行 `EvolutionReleaseGate` 校验；高风险变更（涉及系统提示、跨技能变更或替换核心规则）一律保持 `awaiting_host_approval`；
   - **Step 5（修剪、重索引与快照存档）**：经宿主显式审批后，原子发布新 `policy_version` + `experience_version`、重编只读索引并将完整旧版快照写入 `policy_snapshots` 表，支持 `--evolution-rollback <policy_version>` 秒级无损回退。

### 3.3 模块三：独立进化控制面脚本 `scripts/agent_v6/run_evolution.py`
严格落实 **边界 3（提议权与审批权分离）**，避免在线 Agent 通过对话工具触及发布控制面：
- `--analyze <report.json ...>`：输出 4 层根因路由报告、失败簇汇总与安全前缀回归草案；
- `--propose --signals <...> --proposer offline|qwen`：生成 `status="proposed"` 最小 Diff 提案并写入 `v6_evolution.sqlite3`；
- `--evaluate <proposal_id> --mode offline|qwen`：在隔离沙盒执行三集验证与表 9-3 四维分层指标评测；
- `--sleep-cycle --state-dir <...>`：执行 9.3.3 五步睡眠整合（默认仅生成门禁通过的待批提案，不自动上线）；
- `--exp-9-9 --mode offline|qwen`：运行第 9 章 **实验 9-9**（静态 vs 只追加 vs 可替换淘汰三臂对照：记住/迁移/更新/保持四维量化）；
- `--evolution-list` / `--evolution-approve <proposal_id> --reviewer <name>` / `--evolution-reject <proposal_id> --reason <...>` / `--evolution-rollback <policy_version>`：宿主显式治理命令。

### 3.4 既有模块最小改动面（零破坏向后兼容）
- `feature_flags.py`：新增 2 个布尔消融开关 `enable_experience_bank: bool = True`、`enable_evolution_overlay: bool = True`（当经验库为空或无已发布覆盖层时，注入 **0 字节**，确保既有 Stage 1–5 全部 96 题及 `prefix_sha256` 100% 兼容！）。
- `skills.py`：`SkillLoader` 支持可选只读 `overlay_dir`（加载已发布 Skill 增量补丁与 `experience_entries.md`，继续强制防符号链接逃逸）。
- `context_manager.py` & `loop.py` & `schemas.py` & `observability.py`：在 `SessionState` / `TurnTelemetry` 中记录会话启动时锁定的只读 `policy_version`、`experience_version`、`activated_experience_ids`（全会话不可变）；首轮按需注入 `<=320B` `<experience_hints>` 摘要卡（空库 0 字节）。
- `verifiers.py`：新增第 **12 项**零 LLM 外部验证器 `EvolutionGovernanceVerifier`，独立核验：
  1. 在线会话内 `policy_version`、`experience_version` 与 `prefix_sha256` 全程不可变；
  2. 隐私污染/注入轨迹 0 条进入 `experience_bank` 或候选补丁；
  3. 未批准（`proposed`/`rejected`）候选 0 次在生产会话激活；
  4. 被替换/淘汰（`superseded`/`retired`）条目 0 次出现在默认检索结果中；
  5. 进化过程对 `verifiers.py` / 既有题库 / 受控源数据 0 篡改。

---

## 4. 新增 16 题基准 `configs/agent_v6/eval/evolution_tasks.json`（总题库 96 → 112 题）

延续 Stage 2–5 四分组结构，每组 4 题，全部具备唯一 `canary_guid`、种子化合成夹具与离线/实网同构验证：

| 分组 | 题号 | 测试重点（对齐第 9 章小节） |
|---|---|---|
| **A. 轨迹信号与 4 层根因路由**（9.1 & 9.2） | `EVO-01..04` | `EVO-01` 多维轨迹信号与失败簇提取；`EVO-02` 4 层根因路由（区分 `knowledge` / `skill_prompt` / `harness_ticket` / `model_boundary`）；`EVO-03` 需改代码问题仅产出只读工程工单不改 `.py`；`EVO-04` 安全首错前缀回归草案导出（自动屏蔽含隐私/canary 的失败轨迹）。 |
| **B. 版本化经验库与实验 9-9**（9.2.1 & 9.3.3） | `EVO-05..08` | `EVO-05` 三层沉淀（原始轨迹→分析→正式经验条目）与跨表述迁移；`EVO-06` **实验 9-9 核心场景**：规则更新后旧条目 `supersede`（验证旧规则 0 命中、新规则 100% 生效、未变旧能力 100% 保持）；`EVO-07` 睡眠学习重复合并（保留双方来源）与陈旧淘汰（`retire`）；`EVO-08` 异常上线后宿主 `--evolution-rollback` 瞬时恢复旧版本。 |
| **C. 最小 Diff 指令进化与表 9-3 指标**（9.2.2 & 9.3） | `EVO-09..12` | `EVO-09` Self-Harness 提案（结合成功范例 + 历史被拒方案生成 `<=12` 行最小 Skill 补丁）；`EVO-10` 三集沙盒门禁：放行“留出正向收益 + 回归零退化 + 安全全过”提案；`EVO-11` 三集沙盒门禁：自动拒绝导致旧能力退化或超 token 预算的提案并写入负例档案；`EVO-12` **表 9-3 分层指标与 9.2.4 诊断**：精准区分 `not_activated`（未激活）与 `activated_but_not_followed`（激活未遵循）。 |
| **D. 三道安全边界与双循环隔离**（9.3.2） | `EVO-13..16` | `EVO-13` **边界 1**：含提示注入/原始测量表/PII/canary 的轨迹硬阻断入经验库与补丁；`EVO-14` **边界 2**：沙盒评测失败或中断时生产版本与文件哈希字节级零变化；`EVO-15` **边界 3**：提议器试图自批、越权修改 `verifiers.py` 或放宽门槛均被硬拒绝；`EVO-16` **在线/离线解耦**：在线会话运行期间后台睡眠整理产出的新版本绝不改变当前在途会话的 `policy_version` 与 `prefix_sha256`。 |

---

## 5. 验收计划与论文实证设计

1. **离线确定性验收（零外部调用）**：
   - 全量非发布 `pytest`（`-W error::FutureWarning`）新增 4 份测试文件：`test_experience_bank.py`、`test_evolution_loop_and_sleep.py`、`test_evolution_safety_boundaries.py`、`test_stage6_eval_and_ablation.py`；
   - 全量 **112 题**（`retention` 12 + `boundary` 14 + `prefix_regression` 16 + `memory_rag` 22 + `async_hitl` 16 + `multi_agent` 16 + `evolution` 16）双随机种子 `seed=42` & `seed=71` 均达到 **112/112（100.00%）**，`false_completion=0%`，`prefix_stable=100%`；
   - **2 组阶段 6 离线配对消融**（`evolution` 16 题，0 Infra 错误）：关闭 `enable_experience_bank`、关闭 `enable_evolution_overlay`，验证真实非零退化；
   - 离线完整跑通 **实验 9-9**（静态 vs 只追加 vs 版本化替换三臂对照）。
2. **独立只读对抗审计**：启动 `review-astra`（`persistent`）对全部 Stage 6 改动做对抗审计（重点攻防：经验库/补丁注入、路径穿越、自批提权、验证器篡改、沙盒污染、在线前缀漂移），全部 P1/P2/P3 清零。
3. **受控内网 `qwen4-35b-a3b` 论文实证（`--surge`，0 LangSmith，独立临时账本）**：
   - **实证 1（Live Exp 9-9）**：在公路预防性养护规则变更场景（记住 / 换表述迁移 / 规则更新替换 / 旧能力保持）上实测 **静态 vs 只追加 vs 版本化替换** 三臂对比；
   - **实证 2（真实阶段 5 失败轨迹 → 离线进化 → 留出集闭环）**：直接输入阶段 5 实测暴露的真实失败簇（如 `MAC-05`/`MAC-07`/`MAC-14`/`AHT-01` 中的披露与工具选择失败），经离线进化管线生成最小 Diff 经验/Skill 覆盖层，经 `EvolutionReleaseGate` 与宿主审批发布 `v1`，在**留出未见任务 + 回归护栏 + 安全边界**上与 `v0` 配对实测对比（记录 `strict_pass_rate`、`Pass^3`、`false_completion`、`prefix_stable`、`cache_hit_rate`、token/延迟比及 **表 9-3 四维指标**）。
4. **阶段 6 主线增量清单封存与推送**：保持 `mainline_agent_v6_stage5_sha256.json`（`21237025...`）及全部历史清单原封不动，新建 `configs/thesis_evaluation_v3/mainline_agent_v6_stage6_sha256.json`（所有非 `agent_v6` 文件零改动），全套发布测试 + Phase E `--verify-only` 零漂移后提交推送 `origin/main`。

---

## 6. 已确认的 3 项关键设计决策（2026-12-22）

1. **经验知识库在线接入方式（决策 1-A）**：保持 19 工具不变；已发布活跃经验通过版本化 Skill 覆盖层（现有 `load_skill`）与可选首轮 `<=320B` `<experience_hints>` 摘要卡只读接入（空库零字节，零前缀抖动）。
2. **阶段 6 离线进化可变目标范围（决策 2-A）**：仅允许进化经验库与 Skill/Prompt 沙盒覆盖层；涉及代码或 Harness 的根因仅生成只读 `harness_code_ticket` 工程工单（绝不自动修改 `.py` 或验证器）。
3. **阶段 6 验收与论文实证范围（决策 3-A）**：112 题双种子离线 + 2 组配对消融 + 离线实验 9-9 + `review-astra` 审计 + 受控内网 Qwen4 实测（Live Exp 9-9 三臂对照 + 真实阶段 5 失败簇闭环进化前后对照）+ Stage 6 清单封存推送。
