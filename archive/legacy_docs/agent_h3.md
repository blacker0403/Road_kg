# H3 养护投资与项目组合

2026-12-12 · [编排设计](agent_harness_design.md) · [H2 需求](agent_h2.md) · [本轮报告](../results/research/agent_h3/2e799c11c7cdaab49317d590/report.md) · [复核清单](../results/research/agent_h3/2e799c11c7cdaab49317d590/review.csv)

**本次交付 388 个单元级草案、1,269 个条件备选和 724 条主体费用试算。** 其中 310 个单元能按原检测面做普通路段试算，78 个需要先核结构与专用条件。没有工程师签认、核准资金或有措施响应依据。所有真实草案保留在 H3，尚无正式排序、入库或年度安排。

## 1. 工程师如何使用

| 需要判断的问题 | 打开哪份材料 | 读数边界 |
|---|---|---|
| 哪些位置需要先核现状 | [草案表](../results/research/agent_h3/2e799c11c7cdaab49317d590/projects.csv)和[逐单元证据](../results/research/agent_h3/2e799c11c7cdaab49317d590/projects.jsonl) | 95 个有安全复查线索，264 个有修复或专项复核线索。两者可重叠。保留 H1、H2 任务及病害明细 ID，未将线索判为严重安全事件 |
| 能否合并施工 | [相邻区间](../results/research/agent_h3/2e799c11c7cdaab49317d590/adjacent.csv) | 29 组涉及 79 个草案。要求同管养、路段、方向、车道、结构记录、断面、备选与复核事项，桩号首尾相接。现场和窗口未核，暂不合并 |
| 哪些费用可估 | [三类费用](../results/research/agent_h3/2e799c11c7cdaab49317d590/fees.csv)、[台账与明细](../results/research/agent_h3/2e799c11c7cdaab49317d590/accounts.json)、[备选量价](../results/research/agent_h3/2e799c11c7cdaab49317d590/options.csv) | 参考价按原规格列示。未估项留空。多个备选对应同一需求，最多选一个。已含内容与另计内容要有合同和计量依据 |
| 哪项询价最可能改变选择 | [同一范围价差](../results/research/agent_h3/2e799c11c7cdaab49317d590/sensitivity.csv) | 207 个单元各有三种参考价。621 对比较中 414 对的主体费用顺序可能翻转，207 对区间分离。按 A 下限减 B 上限、A 上限减 B 下限计算，区间不表示概率 |
| 谁来核实 | [复核单](../results/research/agent_h3/2e799c11c7cdaab49317d590/review.csv)与[任务成员](../results/research/agent_h3/2e799c11c7cdaab49317d590/tasks.json) | 按路段和缺证类别合并 47 组。日常复核对象是路段账户，其余对象是草案。签收不会改变工程事实或放行工法 |

**解读实例。** 云罗 G2518 下行 B 车道 K315+100～K315+200，原始 PCI 明细 `SREC_016725` 的 Q462 为 375 ㎡。若全检测面处治，就地热再生主体参考费 18,750～33,750 元，Novachip 24,375～26,250 元，高韧超薄 31,875 元。OGFC-10 缺直接报价。就地热再生与 Novachip 的差额为 −7,500～9,375 元，单凭现有报价无法判定何者成本更低。原表还记录坑槽和纵裂，须先核现场、处治回执、病因及前置工序。该单元未获批准。

**非标准长度。** 同路段下行 B 车道 K345+800～K345+928 长 128 米，Q769 对应 480 ㎡，就地热再生主体参考费为 24,000～43,200 元。程序按 H2 的检查 ID、来源行、年份、方向、车道、起终桩号和原始面积匹配，没有假定所有路段等长等宽。

## 2. 数量、价格和资金三项核对

1. 按 [JTG 5610—2020 第 3.2 节](https://xxgk.mot.gov.cn/2020/jigou/glj/202007/P020200709606741924964.pdf#page=9)、[4.0.5 与第 5 章](https://xxgk.mot.gov.cn/2020/jigou/glj/202007/P020200709606741924964.pdf#page=12)区分检查、日常与养护工程。1,175 条结构台账覆盖七路段两个方向。逐方向核对有无缺口、重叠和申报长度差异，双向路基 656.978 km，桥梁 199,455 m，隧道 40,331 m。方向总长 896.764 km 与路线里程 448.382 km 的两倍一致。结构台账生效时间未核。单向工作指标按双向路基长度之和试列，定期检测另需预算年实际计划车道长度，桥隧单列。
2. H2 有 2,856 个日历窗口，含编制和事件窗口。1,086 个单元有 1,215 条正值病害复查线索。未按日历窗口乘年度指标，未用原检测量推算本期工单。[费用程序](../src/pavement_knowledge/agent/portfolio.py)按一致的工区、内容、空间与时间交集查重复。只有明确指向同合同、同计价依据、全覆盖的已含项才去重。未说明的重叠和部分覆盖须先拆分或复核。缺价格、地区、税费、基期和覆盖证据时，不能报三类正式合计。
3. [原始价格表](../data/raw/养护措施费用.docx)与[核对索引](../configs/agent/h3_reference.yaml)对应 `CREF_009` 沥青加铺 1 cm 高韧超薄 85 元/㎡、`CREF_011` 就地热再生约 4 cm 为 50～90 元/㎡、`CREF_017` Novachip 2 cm 为 65～70 元/㎡。资料价格时点不明。表格行列定位从 0 编号。只匹配已审提取、可核单位、同工法与沥青路面。普通微表处不套超级微表处价格，白加黑和待审单价不引入。
4. **本次研究假设**为整块原检测面、参考规格和主体单价。388 个检测面共 145,773.75 ㎡。其中 46 个跨结构边界、32 个完整落在桥隧，暂停普通路段试算。剩余 310 个共 116,523.75 ㎡。103 个有一种可试算备选，207 个有三种。参考厚度不作为工法适用性证据。必要工序、作业窗口、现场已完成与验收凭据分别核实。
5. 总预算扣除同口径检查、日常、外部预留、未重列的已承诺净额。缺项返回未知，负余额按原值显示。已核预防专项直接作为该池额度。暂缓项目单列加强日常义务，若为专项，另核日常资金来源。多种资金之间没有调配授权时分别检查。

## 3. 哪些比较可以复算

[5310 第 6.2～6.3 节](https://xxgk.mot.gov.cn/jigou/glj/202604/P020260428637192555739.pdf#page=24)要求区分投资效益与项目选择。使用 [5421 附录 C](https://xxgk.mot.gov.cn/jigou/glj/202006/P020230330566512621458.pdf#page=42)、[5142-01 附录 A](https://xxgk.mot.gov.cn/2020/jigou/glj/202108/P020210827331277450621.pdf#page=61)和 [5310 附录 D](https://xxgk.mot.gov.cn/jigou/glj/202604/P020260428637192555739.pdf#page=38)核对计算方法。已查阅 OneDrive 现行规范文件夹的四份原版 PDF，文件摘要和页码见[依据](../configs/agent/h3_reference.yaml)。

- [费用与效益](../src/pavement_knowledge/agent/economics.py)在相同基期、分析期和贴现口径下计算初始费用、逐年工程与日常费用、使用者费用的现值，扣除折现残值后得到 PVC。按最后一次更新费用、已用年数和预期寿命计算残值。EUAC 为净现值乘资金回收系数，零贴现时取分析期平均值。策略交通绕行差异显著时缺使用者费用即停算。仅在有依据且可比时，按年度节点线性插值，以梯形法计算 PCI、RQI、SRI、RDI 各自有无措施的曲线面积差与基线面积之比，再加权得到 `economics.pbi_benefit`。BCR 为该指数除以 EUAC，随金额单位变化，不解释为财务收益率。`condition.pbi_bump` 仅为跳车指数。
- [排序](../src/pavement_knowledge/agent/ranking.py)先核 6.3.1 的安全、持续较差且影响通行、加速衰变初期或显著效益等优先事项。按年度与可调配资金池冻结集合，在同优先层内按 MRI 降序排列。正向和逆向分别采用极差归一化及其反向形式，保留原值、边界、方向、权重和贡献。权重非负、合计为 1。同分并列。缺值、单候选、无批准处理办法的零极差均暂停给出总名次。当前 164 个单元可关联 2025 年收费断面方向自然车流量，不替代 AADT、轴载或车道实测。
- [附录 D 复算记录](../results/research/agent_h3/2e799c11c7cdaab49317d590/appendix_d.json)按示例的 PQI 分界、等级赋分、路龄封顶和示例权重计算。按表列分项精度加权可复现 10 个总分和名次。第 2 项若只在末尾舍入，39.3588… 得 39.4，按表列一位小数分项得 39.3。保留两者，通用排序使用未舍入分数。这些参数未用于七路段。
- [独立合成算例](../results/research/agent_h3/2e799c11c7cdaab49317d590/controls.json)展示 A13～A18。100 万元余额下，主体 60 万元与 35 万元，前置另计 0～15 万元会使合计在 95～110 万元之间变化。5 万元恰好用完，5.01 万元超 100 元，12 万元合计 107 万元。暂缓乙须保留乙的需求，核算甲 72 万元和乙新增日常费用后再判断。调价测试只重算受影响的年度资金池，与全量复算核对。共用分流通道冲突后改期，仍须复核机组与许可。

## 4. 接入 Agent 与复跑

用 [H0 的独立运行环境](agent_h0.md)在仓库根目录执行。当前运行编号绑定 H2 原包、宿主范围、原始来源、代码、配置、Skill、独立票据及文件哈希。相同运行版本重复构建会复用票据。不同用户或路段范围须从其授权 H1、H2 包开始。

```bash
py=environments/agent/.venv/bin/python
"$py" -B scripts/agent_h3.py build --h2-run 3589abc3c4096ac303594ea2
run=2e799c11c7cdaab49317d590
"$py" -B scripts/agent_h3.py status --run "$run"
"$py" -B scripts/agent_h3.py status --run "$run" --task-id H3-3a29547e17bf2db2ad87
"$py" -B scripts/agent_h3.py inspect --run "$run" --segment-id G2518_YUNLUO_DOWN_B_315100_315200
"$py" -B scripts/agent_h3.py inspect --run "$run" --project-id P-270c6bd74a5adaafff78
```

[LangGraph 主图](../src/pavement_knowledge/agent/h3.py)从已校验的 H2 包分别提取工程量价、检查和日常义务。先冻结实测草案，再附加 H2 的预测风险。1,269 条备选中 929 条存在联合区间跨界，保留各自指标和预测年份。未取得预测时保留实测范围。该预测无法说明实施某项措施后会改善多少。未经核实的价格、历史测差与规划假设均未回写知识层。

[投资复核 Skill](agent_harness/skills/pavement-investment-review/SKILL.md)供[投资补证程序](../src/pavement_knowledge/agent/investment_review.py)使用。现场安全、结构边界和修复判别优先转专业复核。其余情况可由可信本机宿主向 `investigate` 传入 LangChain 聊天模型。一次只选择一项调查或暂缓。模型收到临时代号、检查提示和缺证标记，不能提供原始工程量、资金、权重或签认。全网实跑采用确定性路径，模型适配用测试替身验证。没有启用真实外部 LLM，也未进行模型增益实验。

待办保存在 `databases/agent/h3.sqlite3`。确有工程师意见后才运行 `resume --run <运行编号> --task-id <任务编号> --ticket-id <当前票据> --decision <意见>`，前缀同上。`acknowledge_gap` 表示知悉缺项，`return_for_check` 表示退回核查。两种动作都不签认技术方案。票据有效期沿用本地研究配置 7 天。需要重开时使用同一 H2 包及更高的 `build --revision`，旧版票据失效。

## 5. 复现情景对比

以下是**真实备选配合合成假设**的命令行试验。两处单元位于新博 G0422，均以 375 ㎡ 原检测面作条件测算。所选工法、预防专项 50,000 元、比价基期一致、前置费用已含、环境许可、分流安排、优先层和排序权重均为演示假设。没有把测算写入研究包、实际预算或年度计划。该子集的结果不能外推至整条高速。

| 情景输入 | 演示结果 |
|---|---|
| [下限与同通道施工](../results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590/low.json) | [合计 43,125 元](../results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590/low_result.json)，专项余 6,875 元，分流时段重叠 |
| [上限与换期](../results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590/high_shift.json) | [合计 60,000 元](../results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590/price_and_window.json)，专项超 10,000 元。两项假设名次互换，分流冲突消除 |
| [暂缓后一项](../results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590/defer.json) | [专项支出 33,750 元](../results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590/defer_result.json)，专项余 16,250 元。原需求仍保留，另有假设加强日常费 1,000 元待核资金来源 |

```bash
base=results/research/agent_h3_scenarios/2e799c11c7cdaab49317d590
"$py" -B scripts/agent_h3.py simulate --run "$run" --scenario "$base/low.json"
"$py" -B scripts/agent_h3.py simulate --run "$run" --scenario "$base/high_shift.json" --against "$base/low.json"
"$py" -B scripts/agent_h3.py simulate --run "$run" --scenario "$base/defer.json" --against "$base/high_shift.json"
```

在单独副本修改示例即可重算。[情景契约](../src/pavement_knowledge/agent/scenario.py)以元为金额单位，允许精确到分。比较对象取 `items` 全集，每项引用一个已发布的互斥备选编号。`selected=false` 表示暂缓并保留需求。前置状态 `unknown` 保留未知，`extra` 另计，`included` 已含，`none` 无需该项。前置费用已含不证明已施工。施工时段含开始日、不含结束日，未知窗口用 `null`。情景年度和施工日期不可回填到本批决策日之前。

- `budget_kind=total` 需提供 `inspection_yuan`、`routine_yuan`、`reserved_yuan` 和 `committed_net_yuan`，后者只能填未在其他账户重列的承诺净额。未知项使用 `null`，不能用 0 代替。`preventive` 只使用专项额度，加强日常费用另核。
- `factors` 可选原 PQI、标准 PCI、同口径主体及前置费用、车道长度。无权重时填空对象。研究情景的权重与优先层都是输入假设。排序不得改变 H2 技术状态。只有同年度、同一管养主体、同池、同价基和同一批需求才能直接比较。窗口及资源冲突、未满足需求、专项余额与待核日常费用分列。试算不搜索全局最优解。
- 宿主传给经济计算模块的费用和曲线须有 `evidence` 与一致的 `review_status`。只接受经审查资料或独立合成验证，两种资料不能混合算 BCR。审核状态由上游负责核真。本机情景入口不接收自报的措施响应、已批准工法或签章。

[H3 测试](../tests/agent_h3/)覆盖原表回查、几何交叉核对、预算边界、费项去重、效益拒算、整组重算、冲突、情景版本、越权与复核恢复。正式目标、补证计划、入库与年度建议由后续授权阶段处理。
