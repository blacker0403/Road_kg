# H4 动态项目库、滚动规划与年度养护建议

2026-12-12 · [系统编排](agent_harness_design.md) · [H3 量价与组合](agent_h3.md) · [工作台](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/workbench.html) · [全网报告](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/report.md) · [四类材料清单](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/materials.csv) · [新博试排对照](../results/research/agent_h4_scenarios/9ade9a628cb8d594f43b4e3d/README.md)

**本次生成 2027 年建议和 2027～2031 年滚动草案。** 按 2026 年 12 月 12 日的情景日，从下一完整年度开始排五年。工程事实截止 2025 年 12 月 31 日，最新年度评定和 2026 年执行情况待补。2027 年核验列入 0 项、确认达阈暂缓 0 项，工程量与费用未知。现有证据不足以作出正式年度取舍。请先核实 147 个安全线索单元的最新现况和处治回执。

## 1. 从工作台开始

直接在支持本地文件解压和 Web Crypto 的浏览器打开 [workbench.html](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/workbench.html)。该文件内嵌同版压缩快照，无需数据库、模型或联网。文件含原表路径和项目明细，按本地研究资料保管。也可启动已有研究 Demo，进入“性能预测”，展开顶部“养护规划与年度建议”，在同一目录选择 [snapshot.json](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/snapshot.json) 和 [manifest.json](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/manifest.json)。浏览器核对快照 SHA-256 后本地读取，不把文件上传给服务。预测工作区的时间选择不改变已载入的计划版本。

| 要回答的问题 | 工作台操作 | 可以核实的内容 |
|---|---|---|
| 哪些情况要先核查 | 路网总览 → 安全复查单元 | 147 个单元的方向、车道、证据和去向。与维修、修复、预防复核可重叠，不据此判定当前存在安全事件 |
| 哪个分母不足 | 路网总览 → 五项参考差额 | 方向里程、五项历史对照和差额。广云只有 0.456 方向公里可对照，另 74.206 方向公里未纳入，不能据此评价整条路段 |
| 从项目能否查回原表 | 滚动项目库 → 云罗 G2518 → 输入 `K315+100` → 下行 B 车道 K315+100～K315+200 | 原检测面积可追至 PCI 表 Q462 的 375 ㎡，评定记录可追至 R458。4 个互斥备选中，就地热再生的主体条件试算为 18,750～33,750 元，安全现况、修复分流和技术条件仍待核 |
| 预测会改变项目状态吗 | 桩号与证据 → 地图图层 → 2027～2030 年任一年 | 以线性桩号定位，不虚构经纬度。色深为同年各模型与交通情景中 PCI 低于 90 的最高预测概率，表中给出范围。仅供安排调查，不触发入库、工法选择或工程收益 |
| 日常工作如何安排 | 年度建议 → 新博 G0422 → 2 月 | 28 个日间巡查窗口，连同月、季、年和事件窗口共 35 条。跨月窗口不能逐月相加。无时段维修线索另筛 |
| 能否调整资金或窗口 | 资源与送审 → 选择本版试排结果 | 同时加载[示例目录](../results/research/agent_h4_scenarios/9ade9a628cb8d594f43b4e3d/)的 5 个 `*_result.json`。可查看预算扣减、换期、暂缓加强、复查和缺口，清除后仍为原版真实草案 |

工作台 CSV 导出跟随所选路段、筛选条件和图层，导出全部匹配行，包含计划版本。汇总、图层、材料和明细使用同一快照。浏览器导入只校验文件一致性，版本链和本机主体由 CLI 的 `verify` 校验。不要把外部提供的试排 JSON 当作已验证的预算或审核记录。

## 2. 全网底册与建议表

**七路段共 448.382 路线公里。** 主网格 14,824 个，其中 8,634 个五项齐备、5,456 个仅 PCI 趋势、654 个隔离、80 个其他路面。8 个历史变体仅供原表追索。方向评定另有 1,097 条记录，其中 226 条暂留。按可用方向长度加权，合计 707.021 方向公里可作研究对照，189.743 方向公里未纳入。正式应评长度未知。方向公里、车道公里、路线公里各有用途。

| 交付物 | 本版内容与使用边界 |
|---|---|
| [日常表](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/daily.csv) | 共 4,071 行。按Ⅰ级研究假设重建 2027 年 2,856 个自然周期及事件窗口，另列 1,086 个单元的 1,215 条原始正值病害复查线索。窗口不等于工单，不按窗口数计价 |
| [预防工程表](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/preventive.csv)及[附录 E-1 草案](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/appendix_e1.csv) | 388 个原区间，38.873 车道公里，1,269 个互斥备选。95 个有安全线索，264 个涉及修复核查，78 个有结构分界或专用条件缺项。未核准实施年、处治量和资金留空 |
| [暂缓与加强](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/deferred.csv)及[资源复核](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/resources.csv) | 暂缓表按七路段列待核需求。实际未取得地方阈值签认，不生成虚拟延期工单。资金、施工、交通、环保共 28 组缺项，有负责人线索和核查要求 |
| [补测与转办](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/follow_up.csv)及[补查单](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/survey.csv) | 14,832 行去向含历史变体。每个在库草案列详细损坏、结构、功能、病因、范围、工程量、价格和技术签认 8 项要求，共 3,104 行，均未核实 |
| [方向记录](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/directions.csv)及[目标对照](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/targets.csv) | 7 路段 × 5 项。云罗 G2518 可用范围的 MQI 优等路率约 80.38%，与参考要求相差约 9.62 个百分点。资料不全时即使差额为 0 也不能认定达标 |
| [滚动表](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/rolling.csv)及[模型情景](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/forecast.csv) | 35 个路段年度组合。2027～2030 年有 4 模型 × 4 情景，共 448 行汇总，对账 901,760 条逐单元预测。2031 年没有对应模型成果，保留日常周期，预测待更新 |
| [材料和复核索引](../results/research/agent_h4/9ade9a628cb8d594f43b4e3d/materials.csv) | 每个路段各有规划、年度技术状况评定、年度计划和上年执行四份材料。规划与计划为待审稿，评定和执行为补件清单。未对外报送 |

预测直接读取已校验的 S1 单元制品，并与授权范围内的全网汇总对账。PCI 均值使用运营单元，PQI 只使用五项齐备子集。预警期望车道公里按单元原区间长度乘预测概率求和。工作台先在同模型、同情景下汇总选区，再取不同情景的极值。它不代表工程量、置信区间或采取某工法后的改善。分项实测范围仍须独立核实。

## 3. A4 何时调用工具和模型

[LangGraph 主图](../src/pavement_knowledge/agent/h4.py)校验 H3 和上游授权后，按 H2 逐单元核对底册。项目变更与无措施预测对账可并行，随后汇合编制建议、检查输入有无变化、生成待审票据和只读文件。局部变更保留受影响对象、上游去向和失效清单。当前版本会全量重建快照做对账，尚未做增量性能优化。

[年度复核 Skill](agent_harness/skills/pavement-annual-review/SKILL.md)配合[受控取证](../src/pavement_knowledge/agent/annual_review.py)使用。安全线索优先，已有补查变化优先按责任角色返回。其余缺项允许可信宿主传入 LangChain 聊天模型，在四个材料别名和暂缓之间提议下一步。模型只接触局部别名、缺证标记和任务说明，不能生成预算、凭据、签批或写入指令。全网实际运行用确定性路径，默认先核上年执行。模型接入仅用测试替身验证，未调用真实外部 LLM，尚无自适应策略优于固定流程的实验结论。

[版本服务](../src/pavement_knowledge/agent/h4_store.py)将计划文件、版本日志和 H0 会话分开保存。计划 ID 绑定主体、管养范围、情景日、截止日、H3 清单、模型制品、代码、年度组件、配置与 Skill。版本日志位于 `databases/agent/h4_versions/`，复核状态位于 `databases/agent/h4.sqlite3`。同一父版和相同请求重放返回原结果，同动作号改内容或另一请求抢占旧父版会被拒绝。新版本所有票据重开，旧版可回查，旧票据不能签收新版本。磁盘清单和哈希用于本机一致性核对，未提供跨组织身份认证或独立数字签章。

## 4. 只读复跑与试排

使用 [H0 独立环境](agent_h0.md)，在仓库根目录运行。下列命令不签收、不改选项目。相同主体和内容重复构建复用本版。`verify` 核对历史文件与登记摘要，`status` 还要按当前代码和来源重新绑定，查询实际票据状态。下列实例编号仅属于本机本次版本。

```bash
py=environments/agent/.venv/bin/python
"$py" -B scripts/agent_h4.py build --h3-run 2e799c11c7cdaab49317d590
run=9ade9a628cb8d594f43b4e3d
"$py" -B scripts/agent_h4.py verify --run "$run"
"$py" -B scripts/agent_h4.py history --run "$run"
"$py" -B scripts/agent_h4.py status --run "$run"
"$py" -B scripts/agent_h4.py status --run "$run" --task-id H4-983ad5ab749a96006a5a
"$py" -B scripts/agent_h4.py inspect --run "$run" --segment-id G2518_YUNLUO_DOWN_B_315100_315200
"$py" -B scripts/agent_h4.py inspect --run "$run" --project-id P-270c6bd74a5adaafff78
base=results/research/agent_h4_scenarios/$run
"$py" -B scripts/agent_h4.py simulate --run "$run" --trial "$base/shift.json"
```

如需使用研究 Demo，运行 `"$py" -B scripts/knowledge_service.py serve --host 127.0.0.1 --port 8000`，打开[性能预测工作区](http://127.0.0.1:8000/#prediction)。只看年度建议可直接打开独立 HTML。

**如何解释试排。** 每次仅比较输入列出的同版候选，每个项目选一个已有工法。先核上年度状态、达阈、优先层、量价与资源，再查补充调查、工法和价格是否发生变化。安全、修复和结构分界复核不能用假设回执绕过。同一资金池限同管养主体，按优先层和组内 MRI 排序。多池按申报顺序试排，共用分流通道或班组时逐窗检查，施工止日不含。没有搜索全局最优组合。施工、交通和环保核验状态由情景假设提供，尚不能代替材料产能、交通组织设计、排放量与限值的专业核算。

总池可用额按总额扣除检查、基础日常、预留和未重列承诺计算。预防专项与另列日常资金分账。同一加强作业 ID 不能重复计入，已含项目和所谓包干总价仍需回查合同。达阈且未能安排时，保留原需求，关联加强作业、数量、负责人、窗口、复查日和增量费。价格或作业不全时余额可为未知，加计后为负则整套试排标记 `resource_gap`。单项条件试排成功不代表整套可行。

[新博控制实验](../results/research/agent_h4_scenarios/9ade9a628cb8d594f43b4e3d/README.md)使用两处真实候选及合成资金、工法与调查条件。假设净额 43,125 元，乙与甲共用通道的冲突可通过换期解除。净额降到 18,750 元时，甲刚好用尽额度，加计乙的 1,000 元加强巡查后余额为 −1,000 元。补查若同时改价，保留缺口并返回 A3。所有情景均在项目库之外，未写入正式分支。

## 5. 有真实凭据时如何更新

[变更契约](../src/pavement_knowledge/agent/plan_library.py)要求动作编号、对象、原因和证据编号。下例仅展示字段，不代表已取得回执。本次未对真实计划执行这些变更。

```json
{
  "action_id": "example-resurvey-01",
  "action": "resurvey",
  "projects": ["P-270c6bd74a5adaafff78"],
  "reason": "示例，补查发现计价范围变化",
  "evidence": ["example-survey-receipt"],
  "finding": "price"
}
```

核清凭据后，`revise --run <当前版> --change <变更文件>` 将生成新草案。`roll --run <当前版> --h3-run <更新的H3版本> --reason <更新理由>` 用于接收同权限范围、时间不倒退的上游资料。以上子命令均使用 `"$py" -B scripts/agent_h4.py` 前缀。

| 动作 | 输入及结果 |
|---|---|
| `withdraw`、`add` | 退出或重新纳入已有草案。退出后原始需求和证据仍保留。新增的实测需求必须由更新的 H3 带入。换版按需求 ID 保留仍存在的已退出状态，原拆并、时序和复核重核 |
| `merge`、`split` | 合并须连续且管养、路线、方向、车道、结构、断面、备选及复核条件一致。仅能拆回已有原子单元。任一原始需求在同版恰好出现一次 |
| `method`、`move`、`carry` | 分别传 `method` 或 `year`。工法限每个成员都有的备选，调年限五年范围，结转限上一年。只登记提议，不改变设计、签认或开工状态 |
| `resurvey` | `new_measurement` 转 A1，`cause` 转 A2，`method/price/quantity/budget` 转 A3，`window/unchanged` 由 A4 复核。调年、退出再恢复或新假设不能清除尚待重核的依据 |
| `feedback` | 日常实际工单、完成资料、交验或后评估分别提交。日期不得晚于情景日，后两类需匹配同一范围的完成记录。登记为待核回执并交 A1 对源，不自动判为已完工、合格或有效 |

日常反馈的字段示例如下。`projects` 留空，工程完成、交验和后评估则必须绑定一个项目。工作台中的建议窗口编号不能作为实际工单号。

```json
{
  "action_id": "example-routine-01",
  "action": "feedback",
  "projects": [],
  "reason": "示例，收到日常计量与考核材料",
  "evidence": ["example-contract"],
  "feedback": {
    "kind": "routine",
    "record_id": "example-record",
    "observed_on": "2026-08-01",
    "route_id": "G0422_XINBO",
    "work_id": "example-order",
    "measurement": "example-quantity-sheet",
    "assessment": "example-assessment"
  }
}
```

复核人确有意见后可用 `resume --run <当前版> --task-id <任务> --ticket-id <票据> --decision <意见>`。`acknowledge_gap` 仅表示知悉缺项，`return_for_check` 仅表示退回核查。两者都不能批准预算或项目。当前未接正式审批系统。2026 年执行与评定仍需正式清单、凭据和人工核对，单条反馈不会自动填充全年的汇总表。

## 6. 规范依据及使用边界

- [JTG/T 5310—2026 原文](https://xxgk.mot.gov.cn/jigou/glj/202604/P020260428637192555739.pdf#page=25)第 3.1.6、3.3.6、6.4 节、第 7 章及附录 E 用于暂缓后加强日常、项目库建更、资源复核、年度补查、建议表和后评估。五年库至少按年核对，新增检测、前期工作或建设计划变化时更新。本次只生成技术建议，没有安排自动定时作业。
- [广东省高速公路养护管理办法](https://www.zhanjiang.gov.cn/zjsfw/bmdh/glswzx/zwgk/zcfg/content/mpost_2157637.html)第十一、十二、十四、十七至十九、三十一至三十三条用于责任、路段目标、计划和档案。经营管理单位编制，直属上级单位审核。按属地定期报送市交通运输主管部门并抄送市公路管理机构。省级汇总时限不能直接设为路段截止日。办法有效期五年，2031 年计划须复核当时有效依据。
- Ⅰ级日历使用 H2 已核对的 JTG 5110、JTG 5142 周期。交通组织核对 JTG 5421—2018 第 7.5 节。交验材料按 JTG 5220—2020 第 3 章、附录 A 和实际工法匹配，微表处核第 5.3 节，就地热再生核第 5.5 节。[交通运输部对第 5.2.2 条的补充](https://xxgk.mot.gov.cn/jigou/glj/202504/t20250414_4166925.html)限适用的高速公路 SMA 表面层抗滑验收，不能用于触发需求或判定微表处。
- [依据配置](../configs/agent/h4_reference.yaml)记录原文位置、核对过的 PDF 摘要和本地文本摘要。构建时复核本地列明的 MD 文件，PDF 页码与摘要用于人工复核追溯，未自动下载或替换 OneDrive 原件。上游日常和专业文件详见[多规范设计](agent_multistandard_workflow.md)与 [H2 实施记录](agent_h2.md)。

**下一次补证顺序**　先核安全现况及已处治清单，再核 2026 年批复、实际完成与结转、最新评定和分项有效范围。随后核地方阈值、设计与工程师意见、合同及计价基期、可调配资金和共享资源。在这些条件具备前，不得将 388 个候选作为已核准工程，也不能用预测补填外部评定或措施效益。
