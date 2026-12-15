# H0 养护 Agent 运行基础与验收

2026-12-12 · 本机单进程与跨进程验收通过 · [总体设计](agent_harness_design.md) · [业务验收清单](agent_harness/acceptance.md)

H0 解决一个具体问题。程序给出一个待核事项、证据和允许的动作后，怎样只执行被授权的读取，保存结果，并在进程重启后继续复核？本阶段只运行单条只读动作。示例用合成观测演示缺项复核，另以现有 S1 服务独立检查接口。没有调用外部模型或生成养护建议。

## 1. 从仓库根目录复现

使用 [Agent 环境定义](../environments/agent/pyproject.toml) 和 [独立锁文件](../environments/agent/uv.lock)。根目录 `uv.lock` 与现有依赖声明有差异，且四份受保护的实验清单记录了它的哈希。H0 保留根项目及历史环境，用独立 uv 项目以可编辑方式引用当前仓库。基础环境可运行 H0 测试，不需要密钥、工程事实库或预测模型。

```bash
uv sync --project environments/agent --python 3.12 --locked
py=environments/agent/.venv/bin/python
"$py" -B -m pytest -p no:cacheprovider --basetemp="$(mktemp -d)/pytest" -W error tests/agent
```

**跨进程演示。** 下列命令中的每次调用都会启动新进程。首次读取发现 `inspection_date` 与 `sri` 缺失，随后由本地示例身份确认已知悉缺项。

```bash
py=environments/agent/.venv/bin/python
db="$(mktemp -d)/h0.sqlite3"
pending="$("$py" -B scripts/agent_harness.py --db "$db" start)"
ticket="$(printf '%s' "$pending" | "$py" -c 'import json, sys; print(json.load(sys.stdin)["ticket"]["ticket_id"])')"
"$py" -B scripts/agent_harness.py --db "$db" status
"$py" -B scripts/agent_harness.py --db "$db" resume --ticket-id "$ticket" --decision acknowledge_gap
"$py" -B scripts/agent_harness.py --db "$db" status
```

首次查询应见 `awaiting_review`。确认及再次查询应见 `acknowledged`，保持同一 `thread_id`、`action_id` 和原始 `receipt`。确认仅记录复核意见，`receipt.result.status` 仍为 `needs_review`，两个缺项仍在。要试验退回，在新的临时库中将 `acknowledge_gap` 改为 `return_for_check`。省略 `--db` 时，[演示命令](../scripts/agent_harness.py)默认使用 `databases/agent/h0_demo.sqlite3`。可在子命令前传 `--scenario` 区分情景。

**核对真实 S1。** 本机需有原有预测制品、质量清单和预测依赖。以下命令在进程内构造 FastAPI TestClient，无须启动监听服务。

```bash
uv sync --project environments/agent --python 3.12 --locked --extra prediction
environments/agent/.venv/bin/python -B scripts/agent_harness.py check-s1
```

[预检](../src/pavement_knowledge/agent/preflight.py)只调用 `GET /api/v2/health`。要求 HTTP 200、`decision_contract=s1`、`status=ok` 且 `artifacts.quality_manifest` 为布尔真值。超时、缺项或错误版本均拒绝，不切换到旧接口。基础环境缺少预测包时命令提示安装额外依赖。预检仅说明接口就绪，具体对象仍需单独核权限、时点、质量与来源。

## 2. 一次动作的信任边界

| 组件 | 负责的检查与产物 |
|---|---|
| [契约](../src/pavement_knowledge/agent/contracts.py) | 宿主构造 `RunContext` 和 `Issue`，分别描述当前可信身份、权限、时间和版本，以及待核对象、证据与选项。`ActionProposal` 只接收 `issue_id`、`revision`、`option_id`、`evidence_refs` 四个字段。解释文字不进入执行命令 |
| [工具注册](../src/pavement_knowledge/agent/tools.py) | `choices` 过滤组织、路线、角色、阶段、能力和证据时间，`bind` 执行前重新校验并构造 `ToolCall`。引用必须与选项完全一致。工具名称、参数、来源范围和时点由宿主确定 |
| [LangChain 入口与 LangGraph 主图](../src/pavement_knowledge/agent/runtime.py) | `action_tool` 只向模型返回阶段、动作编号、结果状态和缺项。宿主通过 `start/status/resume` 取得完整回执与复核单。`execute` 执行读取，只有明确缺项待核时进入独立的 `review` 节点 |
| [测试](../tests/agent/) | 覆盖伪造字段、越权、错引、未知时间、过期、重放、并发、故障、外来数据库、拒绝审计和重启 |

- **时间约束。** 事实截止日不得晚于决策日。所选证据的可用日晚于截止日时拒绝。严格历史模式下可用日未知也拒绝。程序不自动放宽模式。宿主及工具仍须核实证据本身的来源、时间和版本。
- **会话与版本。** 线程键绑定组织、本人、情景、问题、修订号和选项。执行指纹另含完整上下文、问题、证据内容哈希及工具声明。宿主在每次调用时重建当前授权，工具实现或资料变化时同步更新相应版本。旧绑定不能套用变更后的数据。相同组织、情景和问题启动更高修订后，旧版只能查询历史状态 `superseded`。
- **复核。** 复核单绑定回执摘要、范围、问题版本、基础计划版本和有效期。恢复要求原身份具备 `review_gap`，票据匹配，且当前时刻位于签发时刻至到期时刻的左闭右开区间。到期标为 `expired`，重复启动不续期。重复提交相同意见返回原结果，不同意见会被拒绝。演示有效期 3600 秒仅为样例配置。
- **失败处理。** `ok` 转为 `completed`，`no_data`、`quality_blocked`、`time_unavailable` 转为 `blocked`。工具主动报超时、抛异常或输出不合契约时写 `failed` 回执，不自动重试。工具适配器负责实际 I/O 超时。复核只产生 `acknowledged` 或 `returned`，没有批准工法、改写数据、派工或发布计划的接口。

## 3. 重启与审计

[SQLite 检查点](https://reference.langchain.com/python/langgraph.checkpoint.sqlite/SqliteSaver)使用专用本地文件和同步持久化。同库进程通过文件锁串行完成校验与执行，等待人工时放锁。[LangGraph 恢复时重新进入中断节点](https://docs.langchain.com/oss/python/langgraph/interrupts)，因此将工具执行和复核分成两个节点。无效回复在提交 `Command(resume=...)` 前被拦截。

| 故障发生点 | 实测行为与恢复方法 |
|---|---|
| 读工具已开始，回执还未持久化 | 测试子进程被强制结束。重启后用原输入再次 `start`，相同动作 ID 的读取可能重复。本测试读取两次，最终只保存一份回执。仅可注册允许安全重放的只读工具 |
| 回执已保存，等待复核 | 再次 `start` 或 `status` 复用回执。复核单错误时原等待仍可继续。中间步骤未完成时，按 `recovery_required` 提示用 `start` 恢复 |
| 两个进程同时启动或同时提交相同回复 | 返回相同结果，SQLite 中仅有一次回执写入及一次复核写入 |

回执保留工具版本、动作和输入指纹、证据编号、结果引用或失败类别、耗时和时间。通过身份校验后进入运行器的拒绝仅在 `h0_denials` 留下身份摘要、操作、原因和时间。框架在入口拦下的格式错误可能尚未进入运行器。工具与图入口关闭 LangSmith 自动追踪，宿主仍须控制显式回调和工具行为，避免把原文放进引用或缺项字段。

本机文件、宿主传入的身份与工具实现均处于信任范围内。文件锁只协调使用同一锁的本机进程，哈希用于一致性检查。多人认证、防篡改签名、跨主机调度和业务写入均未实现。旧版 [A19 验收场景](agent_harness/acceptance.md) 的重启与重复提交已有运行基础测试，真实补证与业务签认仍需后续独立验收。

## 4. 本轮验证

- Python 3.12.16，LangGraph 1.3.3，langgraph-checkpoint 4.3.2，langgraph-checkpoint-sqlite 3.2.0，langchain-core 1.9.4，Pydantic 2.14.4。独立锁文件通过离线检查。空目录从本机缓存按锁安装 85 个包，含预测依赖的环境为 105 个包，两者均通过 `uv pip check`。
- 干净环境 `tests/agent` 在警告按错误处理时 **68 项通过**。含预测依赖的环境合跑 **230 项通过**，其中 H0 68 项、既有回归 162 项。仅见 `jieba` 3 条转义序列语法警告。两个环境中的相同用例只计一次。
- 真实 S1 健康检查通过。另复跑 v0.4 [只读设计样例](agent_harness/verify_design.py) 10 个场景，沿用模拟模型，未计入 230 项。9 份受保护清单的 830 条校验记录无漂移。命令见[项目进度](progress.md#2026-12-12-h0-养护-agent-运行基础)。
- 本阶段未启动 H1。底册对账、A1/A2 专业取证、同类问题归并、Skill 调用和真实 LLM 对照仍待实施。
