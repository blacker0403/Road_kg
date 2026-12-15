# 道路养护 Agent 的开源选型与复用依据

2026-12-13 ｜ [详细架构与验收](maintenance_agent_architecture.md) · [当前客户端](maintenance_client.md) · [原 Harness 设计](agent_harness_design.md)

**建议沿用现有 LangGraph 图和 DeepSeek 网关，先补 SQLite 会话恢复、证据引用和可变工作单。** 专业工具保持本地 Python，作业方法采用 Agent Skills，前端沿用现有事件流。Deep Agents 与 DeerFlow 用来核对可复用的实现方式。只有在多服务协作或对照实验需要时再引入额外运行时。

## 1. Claude Code 的参考边界

本次把三类证据分开。现行产品文档说明可观察行为，特定版本的公开源码分析提供内部组织线索，开源框架给出可以逐文件检查的实现路径。本次没有直接复核泄漏源码树、复制专有实现或将其当作可复用授权。也不把特定版本的模块、事件顺序或压缩参数假定为当前产品契约。

| 问题 | 参考证据 | 落到本项目 |
|---|---|---|
| 如何让用户随时改变方向 | [Claude Code 的工作方式](https://code.claude.com/docs/en/how-claude-code-works)与[2.1.88 的共享循环分析](https://keepkeen.github.io/blog/claude-code-source-analysis/) | 进度作为事件，修改目标产生新修订。工具完成后重新看目标，迟到结果不能更新新稿 |
| 为什么工具不只需要函数签名 | [官方 Hooks](https://code.claude.com/docs/en/hooks)、[社区工具系统分析](https://github.com/catyans/claude-code-source-analysis/blob/main/03%20%E5%B7%A5%E5%85%B7%E7%B3%BB%E7%BB%9F.md) | 在提案、授权、执行、回执和交付处设置程序校验。模型不拥有审批、写正式库和对外发布权限 |
| 何时需要子任务 | [官方子代理](https://code.claude.com/docs/en/sub-agents)、[源码架构研究](https://arxiv.org/html/2604.14228v1)与[配套资料](https://github.com/VILA-Lab/Dive-into-Claude-Code) | 独立调查病因反证或量价边界，返回证据与缺项。主线程掌握任务和预算 |
| 如何跨轮延续工作 | [官方记忆说明](https://code.claude.com/docs/en/memory)与[社区按模块分析](https://github.com/catyans/claude-code-source-analysis) | 用户偏好、当前工作和权威工程事实分开保存。压缩前后引用重绑，失效的结论归入历史版本 |

本项目比通用编程助手多出几个需要专门设计的问题。单位、方向车道与事实时点会改变比较结果。预算变动会连带暂缓日常义务。技术结论由现场证据和审核状态限制。工程草案的分支也不能混进实际版。上述约束由项目业务规则确定。

## 2. GitHub 检索结果

核对了下列 15 个仓库的入口源码或文档及许可证。仓库链接直接指向调研时固定的提交和文件，旁边是短提交号。许可证列为仓库声明摘要，分目录、依赖、文档和商标需按实际使用范围另核。核查 README 或源码不代表已经安装或通过兼容性测试。

| 已核文件与提交 | 仓库许可 | 本项目选择 | 可复用方法与限制 |
|---|---|---|---|
| [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph/blob/288f4046d72b2af31b1c5a9b3b8f5ce6a97ed0db/libs/checkpoint-sqlite/langgraph/checkpoint/sqlite/aio.py) · `288f4046` | [MIT](https://github.com/langchain-ai/langgraph/blob/288f4046d72b2af31b1c5a9b3b8f5ce6a97ed0db/LICENSE) | 直接复用 | 对话状态、等待与恢复。独立 SQLite 保存检查点和偏好，H0 审核线程仍然独立 |
| [langchain-ai/deepagents](https://github.com/langchain-ai/deepagents/blob/4da9b411f21e290563efae08353f815d3bac1a7e/libs/deepagents/deepagents/graph.py) · `4da9b411` | [MIT](https://github.com/langchain-ai/deepagents/blob/4da9b411f21e290563efae08353f815d3bac1a7e/LICENSE) | 选用机制，暂缓整包 | 参考计划、文件结果移出上下文、Skills、受限调查。测清模型适配、默认工具和依赖后再作对照 |
| [bytedance/deer-flow](https://github.com/bytedance/deer-flow/blob/8a42822f9036b1fc70276832e848eef8d3f65236/README.md) · `8a42822f` | [MIT](https://github.com/bytedance/deer-flow/blob/8a42822f9036b1fc70276832e848eef8d3f65236/LICENSE) | 借鉴 | 把进行中的目标和约束保留到压缩后。证据笔记带来源。避免直接移入整套通用执行环境 |
| [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code/blob/448c75bb596917ad196cc1fb7558f459c5c50fdd/README.md) · `448c75bb` | [MIT](https://github.com/shareAI-lab/learn-claude-code/blob/448c75bb596917ad196cc1fb7558f459c5c50fdd/LICENSE) | 教学参考 | 用最小工具循环解释模型、行动、观察与恢复。教学重建不能证明闭源产品内部行为 |
| [datawhalechina/Agent-Learning-Hub](https://github.com/datawhalechina/Agent-Learning-Hub/blob/dddf777dde6788228136862f270203424a28efbc/README.md) · `dddf777d` | [MIT](https://github.com/datawhalechina/Agent-Learning-Hub/blob/dddf777dde6788228136862f270203424a28efbc/LICENSE) | 方法索引 | 按 Harness、上下文、记忆、工具、评测组织开发检查表。具体 API 以实现仓库为准 |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/blob/fd1d0adc7105dad0e83199ec5fb860d6312e6760/README.md) · `fd1d0adc` | [MIT](https://github.com/NousResearch/hermes-agent/blob/fd1d0adc7105dad0e83199ec5fb860d6312e6760/LICENSE) | 借鉴 | 把常见处理经验整理成候选技能，保留人在回路中的评审，禁止从聊天自动启用工程规则 |
| [agentskills/agentskills](https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/README.md) · `83021e2b` | [Apache-2.0 代码，文档 CC BY 4.0](https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/LICENSE) | 直接采用格式 | 保留四份 SKILL.md，轻量索引、按需读方法、按证据再取附件。权限登记放在宿主 |
| [langchain-ai/langmem](https://github.com/langchain-ai/langmem/blob/103dbd0c9e11eefd652e792bd4597aece8de2456/README.md) · `103dbd0c` | [MIT](https://github.com/langchain-ai/langmem/blob/103dbd0c9e11eefd652e792bd4597aece8de2456/LICENSE) | 有条件试验 | 参考记忆提取和整理。先只存用户明确要求记住的偏好，暂不启动后台模型提取 |
| [mem0ai/mem0](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/README.md) · `50d6f443` | [Apache-2.0](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/LICENSE) | 参考接口 | 借鉴按主体写入、召回、修订、遗忘。模型生成内容须保留来源类型，不能写入工程事实 |
| [getzep/graphiti](https://github.com/getzep/graphiti/blob/d34b01a4c3931ee320ced9ac72756075f970d3d1/README.md) · `d34b01a4` | [Apache-2.0](https://github.com/getzep/graphiti/blob/d34b01a4c3931ee320ced9ac72756075f970d3d1/LICENSE) | 借鉴时态 | 保留事实有效期、系统得知时点和更正关系。现有时序图谱先承担事实查询，避免双写 |
| [volcengine/OpenViking](https://github.com/volcengine/OpenViking/blob/435740bffe4c27b4a76979998ab3002d1047f475/README.md) · `435740bf` | [主库 AGPL-3.0，子目录分列](https://github.com/volcengine/OpenViking/blob/435740bffe4c27b4a76979998ab3002d1047f475/LICENSE) | 借鉴分层 | 按目录、摘要、原始资料分级召回。已有治理、图谱和检索层继续使用 |
| [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk/blob/51a5962b1e246802a2cca54e8fdf81799c2a30fb/README.md) · `51a5962b` | [MIT](https://github.com/modelcontextprotocol/python-sdk/blob/51a5962b1e246802a2cca54e8fdf81799c2a30fb/LICENSE) | 跨服务时再接 | 独立机构或独立进程提供的证据、标准或计算能力可通过 MCP 接入，校验结构化输出 |
| [langchain-ai/langchain-mcp-adapters](https://github.com/langchain-ai/langchain-mcp-adapters/blob/52a4535f3eb4b98f386836e4d9b8c4cadf99afca/pyproject.toml) · `52a4535f` | [MIT](https://github.com/langchain-ai/langchain-mcp-adapters/blob/52a4535f3eb4b98f386836e4d9b8c4cadf99afca/LICENSE) | 跨服务时再接 | 适配多服务的发现与调用。固定允许工具、权限和版本，同进程无需远程包装 |
| [ag-ui-protocol/ag-ui](https://github.com/ag-ui-protocol/ag-ui/blob/a22e1f3e0e8518701f8c40fe9c6e2494433ef021/docs/concepts/events.mdx) · `a22e1f3e` | [MIT](https://github.com/ag-ui-protocol/ag-ui/blob/a22e1f3e0e8518701f8c40fe9c6e2494433ef021/LICENSE) | 采用事件语义 | 把运行、工具、状态和完成事件映射至现有进度流。保留中文业务工作台 |
| [langchain-ai/agentevals](https://github.com/langchain-ai/agentevals/blob/946ad15b9f2ce9bc9843edd2bb773bd07d78ca7e/README.md) · `946ad15b` | [MIT](https://github.com/langchain-ai/agentevals/blob/946ad15b9f2ce9bc9843edd2bb773bd07d78ca7e/LICENSE) | 参考并对照 | 允许等价的取证顺序，检查必经步骤和禁止动作。计算正确性由本地断言核实 |

## 3. 需要看到源码才能做出的选型

### 3.1 为什么把 LangGraph 留在底层

已有 [H0](../src/pavement_knowledge/agent/runtime.py) 的专业审核与[会话图](../src/pavement_knowledge/agent_client/conversation.py)职责不同。前者已有 SQLite 中断，后者的图未配持久检查点。当前最小改动是为后者补独立的[异步检查点](https://github.com/langchain-ai/langgraph/blob/288f4046d72b2af31b1c5a9b3b8f5ce6a97ed0db/libs/checkpoint-sqlite/langgraph/checkpoint/sqlite/aio.py)与[偏好存储](https://github.com/langchain-ai/langgraph/blob/288f4046d72b2af31b1c5a9b3b8f5ce6a97ed0db/libs/checkpoint-sqlite/langgraph/store/sqlite/aio.py)，保留现有复核线程和候选制品。参考 [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence)和[中断语义](https://docs.langchain.com/oss/python/langgraph/interrupts)，恢复时节点会重新进入，带副作用的部分需单独去重。

### 3.2 为什么先选择性借用 Deep Agents

| 已核入口 | 借用内容 | 落地限制 |
|---|---|---|
| [图工厂](https://github.com/langchain-ai/deepagents/blob/4da9b411f21e290563efae08353f815d3bac1a7e/libs/deepagents/deepagents/graph.py#L296-L326)与[依赖声明](https://github.com/langchain-ai/deepagents/blob/4da9b411f21e290563efae08353f815d3bac1a7e/libs/deepagents/pyproject.toml) | 观察计划、工具、中间件和子任务如何组合 | 调研快照的包版本为 0.7.49，需要 langchain 1.6 以上且低于 2，同时有额外模型依赖。当前 DeepSeek.choose 返回自定义 Choice，不能直接传给通用图工厂 |
| [Skills 中间件](https://github.com/langchain-ai/deepagents/blob/4da9b411f21e290563efae08353f815d3bac1a7e/libs/deepagents/deepagents/middleware/skills.py) | 先加载技能索引、任务需要时再读具体方法 | 宿主按角色和版本收窄目录，附件留本机 |
| [文件中间件](https://github.com/langchain-ai/deepagents/blob/4da9b411f21e290563efae08353f815d3bac1a7e/libs/deepagents/deepagents/middleware/filesystem.py)和[后端协议](https://github.com/langchain-ai/deepagents/blob/4da9b411f21e290563efae08353f815d3bac1a7e/libs/deepagents/deepagents/backends/protocol.py) | 大表保存为受控成果，模型只取摘要和引用 | 默认文件工具含编辑和写入，命令能力取决于后端。养护客户端只开放已登记成果读写接口 |
| [子任务](https://github.com/langchain-ai/deepagents/blob/4da9b411f21e290563efae08353f815d3bac1a7e/libs/deepagents/deepagents/middleware/subagents.py) | 在独立上下文处理证据密集问题 | 限工具、限预算、限可见对象、无递归委派 |
| [摘要](https://github.com/langchain-ai/deepagents/blob/4da9b411f21e290563efae08353f815d3bac1a7e/libs/deepagents/deepagents/middleware/summarization.py)和[官方上下文说明](https://docs.langchain.com/oss/python/deepagents/context-engineering) | 长工具回执外置，必要时压缩 | 强制保留反证、引用、版本和未决问题。远程摘要也计费并受脱敏约束 |

可以在隔离环境比较“原生 LangGraph 加少量中间件”和“裁剪后的 Deep Agents”。两组使用同一模型网关、输入、工具白名单、调用额度、专业核验器和盲评任务。先验证是否能关闭不必要工具、是否能捕获全部模型请求、是否能在中断重入时避免重复。通过后再比较代码维护量、可完成率、时间与成本。

### 3.3 哪些记忆值得自动保留

[DeerFlow 的上下文](https://github.com/bytedance/deer-flow/blob/8a42822f9036b1fc70276832e848eef8d3f65236/docs/guide/context.md)、[记忆](https://github.com/bytedance/deer-flow/blob/8a42822f9036b1fc70276832e848eef8d3f65236/docs/guide/memory.md)和[技能工具说明](https://github.com/bytedance/deer-flow/blob/8a42822f9036b1fc70276832e848eef8d3f65236/docs/guide/skills-and-tools.md)适合参考活动目标的保留、有来源的笔记和按需工具。对本项目，一次被用户纠正的“单位数和里程占比混淆”应先转成回归样例，不能自动升级成新的规范解释。长期记忆产品能处理召回，工程可信度仍要依赖真实来源、审核和版本。

[Agent Skills 规范](https://agentskills.io/specification)可以直接指导现有四份作业方法的封装。[OpenViking](https://github.com/volcengine/OpenViking/blob/435740bffe4c27b4a76979998ab3002d1047f475/README.md)的分层召回可用已有本地索引与结果引用实现。先在本地比较命中率、取证耗时和敏感字段暴露量，再判断是否需要新的上下文数据库。

### 3.4 MCP 需要单独处理兼容性

[MCP 架构](https://modelcontextprotocol.io/docs/learn/architecture)与[工具协议](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)可指导跨进程发现、调用和结构化回执。[适配器依赖](https://github.com/langchain-ai/langchain-mcp-adapters/blob/52a4535f3eb4b98f386836e4d9b8c4cadf99afca/pyproject.toml)在所查快照为 0.3.2，声明 `mcp>=1.24,<2` 和 `langchain-core>=1.3.3,<2`。[Python SDK 主分支说明](https://github.com/modelcontextprotocol/python-sdk/blob/51a5962b1e246802a2cca54e8fdf81799c2a30fb/README.md)已介绍 v2。不能直接拼接两个仓库的主分支示例。接入时锁定兼容版本，按[客户端实现](https://github.com/langchain-ai/langchain-mcp-adapters/blob/52a4535f3eb4b98f386836e4d9b8c4cadf99afca/langchain_mcp_adapters/client.py)核对连接生命周期、工具重名、超时、取消和错误处理。来源可信度、权限与审批仍由本机决定。

## 4. 本地小试与可复查证据

使用项目独立环境，未改依赖和锁文件。检查时 LangGraph 为 1.3.3，langgraph-checkpoint-sqlite 为 3.2.0，langchain-core 为 1.9.4，langchain-openai 为 1.8.9。检查时未安装 langchain 总包、deepagents、langmem、MCP Python SDK、langchain-mcp-adapters 与 agentevals。旧设计文档描述的是另一个时间点的环境。

在仓库根目录运行[合成脚本](../results/research/agent_harness_survey/20261213/probe.py)，已有[本次输出](../results/research/agent_harness_survey/20261213/observed.jsonl)。这两项保存在本地研究结果目录，随仓库忽略规则管理。

```sh
environments/agent/.venv/bin/python -B results/research/agent_harness_survey/20261213/probe.py
```

| 验证 | 观察到的结果 |
|---|---|
| 第一个进程把合成目标、表格别名、样本数写入检查点，等用户选东或西，然后正常退出 | 暂停成功，表格引用为 synthetic-table-1 |
| 第二个进程读取同一线程并恢复 | 找回 draft-1、compare、表格别名与样本数 4，选择 east 后正常完成 |
| 另一个线程、另一个偏好命名空间 | 两次读取均为空 |
| 单独保存汇报格式偏好，再重启读取并删除 | 读回 two-sentences，删除后读取为空 |

测试使用临时数据库，进程结束自动清理。没有连接实际客户端、工程库或外部模型。这里只验证已安装组件在合成任务下能跨进程恢复引用并逻辑删除偏好。尚未验证突然掉电、并发写入、用户认证、跨设备、真实会话迁移和前端恢复，不能据此宣布客户端已具备持久记忆。

## 5. 选型复议条件

- 如果多轮任务主要失败在遗漏目标、混用证据和旧表序号，优先修工作单、引用和校验，先测实际改善。
- 如果新增能力反复需要相同的摘要、子任务和上下文装配代码，且通用框架通过权限与成本对照，再考虑采用其运行时。
- 如果多个部门开始独立部署工具，或专业服务必须隔离运行，再增加 MCP 网关。
- 如果长期偏好和案例召回已出现实测瓶颈，先定义召回标注、错误记忆与遗忘测试，再比较记忆框架。原始事实库、规则审核和工程档案继续各自负责原有职责。
