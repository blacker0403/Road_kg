# C5　把专业能力接入日常工作与年度建议

[总方案](README.md) · [C5 验收](acceptance.md#c5) · [上一阶段](04_scenarios.md) · [下一阶段](06_evaluation.md)

**交付目标**　同一个主 Agent 能处理数据质量核查、技术诊断、工法反证、投资与优先排序、项目库差异、日常工作以及年度建议。按用户需要组合 A1～A4，任一专业可以单独响应。复杂任务下专业角色只负责自己的子问题，并交回可复查的结果。

## 1. 接入原则与技术入口

第一步使用已核制品，第二步适配不写正式库的专业计算，第三步才引入隔离的专业调查。拟增 `client/specialists/`，按实际接入能力分成 evidence、diagnosis、investment、annual 四个适配模块。统一接入 C3 工具目录，不能由模型动态导入函数。下方是拟开放的动作名，右栏为当前存在的本机程序。

| 角色与动作 | 输入与输出 | 复用实现 |
|---|---|---|
| A1　inventory_check、trace_source、group_gaps | 范围、时点、证据引用 → 覆盖、原表定位、冲突和按来源归并的补件 | [inventory](../../src/pavement_knowledge/agent/inventory.py)、[s1.read_source](../../src/pavement_knowledge/agent/s1.py)、[evidence.group_requests](../../src/pavement_knowledge/agent/evidence.py) |
| A1　lookup_rule、find_cases | 工程对象、知识时点、适用阶段 → 条款版本、审核、相似与反例、可比字段 | [DecisionKnowledge](../../src/pavement_knowledge/knowledge_v3/decision_context.py)、[证据打包](../../src/pavement_knowledge/knowledge_v3/evidence_packer_v3.py)、[规则注册表](../../src/pavement_knowledge/knowledge_v3/rule_registry_v3.py) |
| A2　assess_need、compare_methods、check_counterevidence | 同版观测、历史、已审规则和专业阶段 → 需求去向、竞争病因、工法条件和最小补测 | [needs](../../src/pavement_knowledge/agent/needs.py)、[diagnosis](../../src/pavement_knowledge/agent/diagnosis.py)、[preventive](../../src/pavement_knowledge/agent/preventive.py) |
| A3　check_cost、compare_options、rank_group | 需求、候选、核定计量和比较依据 → 金额或区间、缺项、敏感性、排序组 | [quantities](../../src/pavement_knowledge/agent/quantities.py)、[economics](../../src/pavement_knowledge/agent/economics.py)、[ranking](../../src/pavement_knowledge/agent/ranking.py)、[portfolio](../../src/pavement_knowledge/agent/portfolio.py) |
| A4　check_register、compare_schedule、assemble_draft | 已核版本、年度、日常义务和四类资源 → 项目差异、待审计划、补查和材料 | [plan_library](../../src/pavement_knowledge/agent/plan_library.py)、[annual_trial](../../src/pavement_knowledge/agent/annual_trial.py)、[annual_snapshot](../../src/pavement_knowledge/agent/annual_snapshot.py)、[h4_store](../../src/pavement_knowledge/agent/h4_store.py) |

**不要让模型启动全量构建脚本。** H1～H4 的 build、publish、create、review 等入口可能建立版本或票据。对话层先用 open_run、open_h2、open_h3、open_plan 及只读制品。重算仅调用已验证的纯计算或隔离副本，构建、发布及签认沿用各自受控流程。已有专业入口若接收 BaseChatModel，首版明确传入本地确定性路径支持的空模型，避免绕过统一网关另发远程请求。

## 2. 专业协作协议

### 2.1 什么时候委派

| 情形 | 调度方式 |
|---|---|
| “查一个单元的来源” | 主 Agent 直接调 A1 只读工具 |
| “这个候选还缺什么证据” | 读取 A2 条件矩阵，结合 A1 定位缺项，通常无需子 Agent |
| “一组人查结构反证，另一组核前置金额” | 两项证据相互独立时派发两个受限调查，分别持有独立上下文和预算 |
| “核对全路网项目库和日常计划” | 程序按完整范围批量对账。仅对争议组或解释性问题发起调查 |
| “现场核实结果下周才到” | 为该议题保存独立问题记录，不让整条主图等待。其余项目继续处理 |

### 2.2 委托与结果

父任务传 `investigation_id、parent_task、revision、question、scope_ref、snapshot_ref、allowed_options、evidence_refs、budget、stop_when`。模型只看别名与获准的摘要，不能扩大主体、范围或工具集。子任务不递归委派、不自批、不写正式库。

每个子任务必须区分执行状态、证据质量和业务结论。以下为一份合成的本地返回示意，所有引用都要能在父任务权限下重绑。

```json
{
  "investigation_id": "review-B",
  "role": "A2",
  "execution": "ok",
  "decision": "needs_review",
  "supported": ["observed_distress_requires_check"],
  "counterevidence": ["structural_cause_not_excluded"],
  "evidence_refs": ["ev-21", "ev-25"],
  "gaps": ["current_site_receipt", "layer_confirmation"],
  "changes_if_resolved": ["method_eligibility", "quantity_basis"],
  "next_owner": "路面专业工程师"
}
```

单项专业调用映射到 [H0 契约](../../src/pavement_knowledge/agent/contracts.py)。宿主构造 RunContext、Issue、ActionOption，只允许模型从选项中提出 ActionProposal，严格核 issue_id、revision、option_id、evidence_refs。通过 [ToolRegistry.bind](../../src/pavement_knowledge/agent/tools.py)再次确认范围、能力及资料时点。H0 的 ToolResult 状态原样保存，外层补充执行失败和失效标记。多路段任务按授权的真实 route_id 分片，各片有独立授权和覆盖核对，不能把“全网”伪造成一个路段 ID。

子任务汇合时先比对象、时间、范围和来源。相同来源的重复意见去重，冲突保留双方证据。共同输入导致的同一错误不会因两个模型同意变成独立证实。人工问题登记为未决事项。已有审核票据必须由原专业流程核实，不能从对话“同意”生成批准信号。

## 3. A1～A4 各自的计算边界

### A1　数据治理、时空关联与证据检索

- 已治理数据走冻结快照和只读 DuckDB，Neo4j、Qdrant 或文本检索用于定位，回到同版事实与原始出处。查来源须同时匹配管养段、方向、车道、桩号、年份、稳定 ID 与源行。分页不全、重复键和不一致快照阻断受影响结论。
- 对用户提供的新材料先另存暂存批次，做哈希、表头与单位候选、桩号方向、重复与冲突、覆盖差异和受影响对象报告。复用 P0～P2 已有治理方法。字段映射待审时不改变事实库，用户可先查看差异。新快照经原工程流程发布后，以新版本重新绑定。
- 严格历史、回顾解释、运营预测使用不同模式。追溯资料需检查观测期与可见时间，历史案例不得使用未来资料或同工程相邻样本冒充独立证据。无养护标注只能说明未知。案例类比需展示相同点、缺项和反例，不能直接推导工法资格。
- 核对全量底册时每个主网格恰有一个质量或覆盖去向，业务义务可以多项重叠。按资料来源合并调阅申请后，再展开核对每条成员。参考 [H1 记录](../agent_h1.md)。

### A2　技术状况、病因和需求

- 分开实测状况、诊断假设、预测预警、研究参考表命中与已核技术适用。五项齐备、PCI 单项、隔离及其他路面按原口径处理。存在质量隔离时不暴露受限分值，不借邻段补齐。
- 同一对象允许有巡查、局部维修、预防研究与修复核查等多项任务。按现场现况和已有回执区分历史线索、待核异常及现时紧急情况。后者优先提示责任人处理，普通对话不代派工。
- 已审规范矩阵按适用日期、路面、技术阶段和范围筛选工法。逐条列满足、否决、未知、冲突、前置条件，保留原始状态码。工法数量从有效注册表读取。预防预筛和正式适用结论分开，预测区间不能填实测条件。
- 需要判断病因时提出可相互区分的解释、支持和反证。选择最能改变去向的下一项检查。缺席的复查、拟进行的前置工序都不能写成已完成。参考 [H2 记录](../agent_h2.md)。

### A3　量价、投资效益与优先排序

- 每个需求最多选一个互斥备选。合并调查时保留所有原子需求。检测面积、处治量与结算量分别保存。账本区分检查、日常、工程，已含项需要合同、作业、时空范围和基期支持。
- 参考单价只能给条件性估算。比较同一分析期与基期的方案，先检查初建、后续费用、使用寿命、残值、折现和用户费用口径。能够核费时才算费用现值或等额年费用。缺成对干预响应和权重证据时效益及效费比保留空值。无措施预测不得替代干预效果。
- 排序按年份和资金池形成可比组。优先类别、因子方向、权重及依据均需可核实。缺值、零极差、并列和单项目分别处理，不能偷偷用 ID 打破同分。改变组成员或因子会影响其他成员的归一化和名次。参考 [H3 记录](../agent_h3.md)。

### A4　动态项目库、滚动规划和年度建议

- 读取既有增补、退出、方案变更、时序调整、结转和前期工作进展。对话内基于 C4 形成变更建议，模拟合并、拆分、恢复时核需求守恒。保留旧版、原因、责任和补查记录。实际变更须走既有登记流程。
- 路网规划对照养护目标、现状、可用预测年和项目储备，逐年列条件与缺口。年度建议另核上年执行、日常底线、暂缓加强、资源四项以及初选后的病因、对策和资金变化。窗口、维修记录、工程备选和已确认项目分别计数。
- 对照 [JTG/T 5310—2026 本地检索稿](../../data/standard/JTG_T%205310-2026%20公路养护决策技术规范.md)第 3.1.6、3.3.6、6.2～6.4、7.1～7.4 及附录 D、E，并按[多规范适用表](../agent_multistandard_workflow.md)核技术阶段。保持“应、宜、可”差别。法规或规则尚未核审时只提交研究对照，不能借作业方法启用。版本与字段对应详见 [H4 记录](../agent_h4.md)。

## 4. 两条必须跑通的业务路径

**单点路径。** “云罗 G2518 下行 B 车道 K315+100～K315+200 为什么既要日常复查又是预防候选？哪些条件会改变判断？” A1 回指检测与病害来源，A2 分列历史坑槽、纵裂、修补痕迹、需求参考命中和调查优先事项。A3 仅在用户追问费用时展示原检测面积 375 ㎡ 与条件性估价的边界。不能拿原观测证明今天仍有隐患、用检测面积代替核准工程量或把互斥方案加总。依据见[与该位置对应的 H2 案例](../agent_h2.md)和[H4 回查入口](../agent_h4.md)。

**路网路径。** “基于已有资料，整理 2027 年日常和预防养护年度讨论稿，并说明规划期内还缺什么。” 以现有登记研究版核对下表。从一个对象到全网时必须重新检查授权与覆盖，不能把选区统计直接扩为路网。

| 交付件 | 本版开发对账点 | 用户可查看 |
|---|---|---|
| 底册和覆盖 | 14,824 = 8,634 五项 + 5,456 PCI 单项 + 654 隔离 + 80 其他路面 | 路段覆盖、排除原因、时点与来源 |
| 日常安排 | 2,856 个研究假设窗口，另有 1,086 个单元和 1,215 条维修复核记录 | 周期、责任、待核量与处治回执。跨月窗口按唯一键去重 |
| 预防工程储备 | 388 个候选、1,269 个互斥备选。95 个涉及安全线索，264 个涉及修复核查，两组可交叉 | 需求、反证、适用条件、暂缓及补查 |
| 投资与年度建议 | 原研究版核验列入 0，实际预算、量价、上年执行和签认待核 | 可比较项、资源缺口、材料与送审条件。不得解释成无需求 |
| 滚动规划与图表 | 2027～2031 年规划期。2031 年未提供对应预测 | 桩号带、分年表、日历、情景差异，不虚构坐标或填平缺失年份 |

## 5. 开发拆分、验收和回退

1. **C5.1** 先接 A1 的本地取证与新材料差异预检，后接 A2 单点需求和工法矩阵。用已知单元逐行比对来源。
2. **C5.2** 接 A3 量价与分组排序，接 A4 版本差异和年度材料。分别用缺证输入与齐备合成输入检查输出边界。
3. **C5.3** 给确需分离的问题加 LangGraph 受限子图。先单任务、再独立只读并发。对同一个输入比较串行与并行合并后的业务结果。
4. **C5.4** 把同一个已核成果对象交给对话、证据抽屉、图表和导出。核对版本、单位、范围及引用一致。复用现有只读年度视图，新增 UI 放在客户端，避免改变 H4 已绑定静态文件。

详见[验收表](acceptance.md#c5)。如果某一适配失败，停用该动作，明确欠缺资料，仍可读取原研究报告。专业子图不可用时按本地工具串行执行，不把工具故障解释为工程上不适用。

