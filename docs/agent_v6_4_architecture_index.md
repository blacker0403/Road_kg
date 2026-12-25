# Agent V6.4 技术索引

[配置](../configs/agent_v6_4/orchestration_v6_4.yaml) · [48 题契约](../configs/agent_v6_4/eval/unified_4layer_tasks.json) · [流水线](../scripts/agent_v6_4/run_agent_v6_4.py) · [测试](../tests/agent_v6_4/)

| 模块 | 接口 | 输入与约束 |
|---|---|---|
| A | [版本绑定](../src/pavement_knowledge/agent_v6_4/stack_unification.py) | 默认 `legacy` 使用 K4.1 / P3.1 / D3。`research_v4` 构造和分发时核验 K4.2 / P3.3 / D4 三份清单。地区项目记录 `v3_3_regional` / `agent_v5_regional_library`。S03 只支持经典栈。 |
| B | [工程原语](../src/pavement_knowledge/agent_v6_4/road_engineering_primitives.py) | 整米左闭右开区间，百米对齐只扩展检索范围。分别统计已测结论未知、未测、未定位与冲突范围。冲突计入覆盖上界并要求复核。 |
| C | [五阶段编排](../src/pavement_knowledge/agent_v6_4/domain_orchestration.py) · [技能](../configs/agent_v6_4/skills/) | 诊断 → 安全预检 → 双轨预测 → 方案与补测价值 → 分层交付。L1 单体，L2/L3 串行复核，沿用 3 个只读角色，深度 1。 |
| D | [双层门禁](../src/pavement_knowledge/agent_v6_4/gate_calibration.py) · [运行时](../src/pavement_knowledge/agent_v6/loop.py) | 研究栈按轮次、版本、范围与参数去重读取，保留最后交付步。D4 全量成果行分别核对宿主约束、候选声明。原子披露等价不豁免红线。 |
| E | [配对评测](../src/pavement_knowledge/agent_v6_4/benchmark_v6_4.py) · [经验演化](../src/pavement_knowledge/agent_v6_4/evolution_v6_4.py) | 48 题按题配对，每题重复 3 次。另设 12 个留出场景。临时 SQLite 内验证拒绝、启用和回滚。 |
| F | [制图](../src/pavement_knowledge/agent_v6_4/figures_v6_4.py) | 只读表格，PingFang SC，600 DPI PNG，SVG 文字转路径。 |

**规范边界**　当前语料缺少 JTG H30-2015、JTG B01-2014 的直接阈值条款。保留交叉引用与桥隧验算原文。缺项标记 `L1_unverified_precondition`，继续初筛和补测排序，禁止据此承诺半幅、借道或净空合规。

**结构预检**　按 JTG 5142-2019 §12.1.4，隧道功能性罩面和铣刨重铺均触发净空核算，含等厚铣铺。结构未知时标记 `structure_pending_review`。

**离线工作台**　内置 D4 按年限和指定预算精确取档，缺档返回 HTTP 422。比较使用各档方案 ID。多策略后台任务在入队前拒绝。预测视图使用成果指标对应的基期、年度值和上下界。

## 2026-12-24 历史 Qwen4 实测

[三批诊断](../results/research/agent_v6_4/tables/real_benchmark_diagnosis.csv) · [分层复核](../results/research/agent_v6_4/tables/real_benchmark_by_level.csv) · [阻塞明细](../results/research/agent_v6_4/tables/real_benchmark_blockers.csv) · [图 1](../results/research/agent_v6_4/figures/fig_a64_1_real_benchmark_diagnosis.svg)

V63 / V64 / V65 各 100 题，批次独立。O3 分层表由各批交付复核 JSON 与逐题 CSV 交叉核对。V65 的 `empty_sim_touched_default_road` 有 **0/1 差异**，交付复核记 0、运行核验记 1。保留两列，不并入离线配对。

## offline_deterministic 离线确定性评测

| 索引 | 数据表 |
|---|---|
| [图 2　五臂消融](../results/research/agent_v6_4/figures/fig_a64_2_four_layer_ablation_and_blockers.svg) | [总表](../results/research/agent_v6_4/tables/ablation_5arm.csv) · [逐题](../results/research/agent_v6_4/tables/ablation_tasks.csv) · [分层](../results/research/agent_v6_4/tables/ablation_strata.csv) · [配对检验](../results/research/agent_v6_4/tables/ablation_paired.csv) |
| [图 3　领域编排与门禁](../results/research/agent_v6_4/figures/fig_a64_3_domain_orchestration_and_gate.svg) | [角色](../results/research/agent_v6_4/tables/domain_specialists.csv) · [逐轮路由](../results/research/agent_v6_4/tables/domain_routes.csv) · [签名重放](../results/research/agent_v6_4/tables/gate_replay.csv) · [判定明细](../results/research/agent_v6_4/tables/gate_replay.json) |
| [图 4　演化闭环](../results/research/agent_v6_4/figures/fig_a64_4_evolution_closure_and_exp99.svg) | [Exp 9-9](../results/research/agent_v6_4/tables/exp_9_9.csv) · [逐次记录](../results/research/agent_v6_4/tables/exp_9_9.json) · [拒绝、启用与回滚](../results/research/agent_v6_4/tables/evolution_closure.json) |

本地结构化任务不调用外部模型。MAC/MRG 依据诊断记录与任务契约重建。token 比来自字节估算，延迟比来自串行步数。参考费用与研究排序仅供辅助决策。

- O4a 五臂通过数为 B0 10、B1 17、B2 27、B3 39、B4 46，各 48 题。O2-L3-U-47 同时要求五年期与 61 段。
- B4 使用自然问题检索，未传任务族。相对 B3 增益 14.58 个百分点，配对 Bootstrap 95% 区间 [4.17, 25.00]，双侧精确 McNemar p = 0.015625。O2-L3-C-38 和 O2-L3-C-40 未通过。
- 签名重放 11/11，硬红线 5/5，措辞误拒 4 → 0，空结果恢复 2/2。
- 留出 2/12 → 9/12，增益 58.33 个百分点，95% 区间 [33.33, 83.33]，p = 0.015625。未检索到经验的场景为等厚铣铺、同格冲突和应急路肩。等厚隧道铣铺已触发结构预检，留出交接仍缺该项。
- 退化策略被拒，生产摘要未变。临时库 `pol_0000 → pol_0001 → pol_0000` 精确回滚，保留与安全退步均为 0。

## 构建与核验

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/agent_v6_4/run_agent_v6_4.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/agent_v6_4/run_agent_v6_4.py --verify-only
```

[O2 来源](../results/research/agent_v6_4/tables/provenance.json) · [输出清单](../results/research/agent_v6_4/manifest.json) · [图件核验](../results/research/agent_v6_4/figure_validation.json) · [运行记录](../results/research/agent_v6_4/agent_v6_4_report.md)

仅在当前主线清单指向 Agent V6.4 且 `verify_mainline` 无漂移时标记已登记。
