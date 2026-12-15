# 路线 A（P10—P17）独立评价与科研冻结协议

> 版本：`1.0.0-route-a`｜冻结阶段：P10｜状态：已冻结（算法开发与调参前生效）  
> 配套配置：[protocol.yaml](../configs/research/protocol.yaml) · 设计依据：[knowledge_layer_research_design.md](knowledge_layer_research_design.md)

## 1. 三套实验口径严格分离原则

本项目在论文与代码仓库中同时维护三类不可混算的实验口径：

1. **P8 历史初始基线（只读归档）**：位于 `data/benchmark/benchmark.jsonl`（268 题）与 `results/evaluation/`（1,567 条逐题记录），反映 v0.8.0-p8 首次冻结实测表现（含规则必要条件漏拦截与多跳排序截断真实错例）。
2. **P9 缺陷修复同题回归（兼容性验证）**：位于 `results/delivery/p9_regression*.json*`，仅证明已知缺陷在原 268 题上的回归修复与 14 项 API 契约兼容性，**不计入独立泛化样本量**。
3. **路线 A（P10—P16）专项与独立评价**：位于 `data/benchmark/research/` 与 `results/research/p10..p17/`，按预先注册的分组隔离、预算和指标独立评估。

## 2. 防泄漏分组与开发/测试划分协议

### 2.1 跨阶段道路一致性隔离
为防止 P8 已接触路线与路线 A 开发调参交叉污染，路线 A 沿用与 P8 相同的管养路段级隔离边界：
- **开发集（`dev`）管养路段**：`G2518_YUNLUO`（云罗 G2518）、`S14_XINYANG_EAST`（新阳东 S14）、`S14_XINYANG_WEST`（新阳西 S14）。
- **独立测试集（`test`）管养路段**：`G80_GUANGYUN`（广云 G80）、`S51_YUNLUO`（云罗 S51）、`G0422_XINBO`（新博 G0422）、`S6_HEHUIGUAN`（河惠莞 S6）。

> 特例核查：`S14_XINYANG_EAST` 与 `S14_XINYANG_WEST` 在 2017—2023 年共享走廊级交通汇总断面，二者同置于 `dev`，消除跨集共享交通记录泄漏。

### 2.2 连通分量分组（Connected-Component Grouping）
每道评价题计算复合分组键 `group_id`：
- 工程题优先绑定 `(route_id, spatial_eval_block_id)` 或 `(route_id, km_band / project_group_id)`；父子案例、相邻百米单元、同一候选工程组（`case_group_id`）、同一空间评估块（`spatial_eval_block_id`）及同一原题的受控扰动变体（T1—T6）强制归入同一 `group_id`。
- 规范题与规则题按 `(standard_topic_family, treatment_or_concept_id)` 分组，同一条款簇的单跳、组合、版本截面与反例变体保持在同一 `split`。
- 近重复隔离：建立 `data/benchmark/research/historical_exclusion_registry.json`，登记 P8 全部 268 道题的目标 `(segment_id, year, indicator, case_id, clause_set)` 签名，路线 A 独立测试题禁止复用 P8 同签名原题。

### 2.3 开放语料候选隔离规则
案例检索候选库使用对应集合可用工程档案（默认组内同分区或全库留一道路设置显式区分），但每次查询严格排除：
1. 查询案例自身（`case_id`）；
2. 同一父案例及同父下所有兄弟子案例（`parent_case_id`）；
3. 同一候选工程组（`case_group_id`）及同一跨年空间评估块（`spatial_eval_block_id`）；
4. 标注年份或后测年份晚于查询截止日（`as_of_date`）的记录；
5. 跨道路泛化模式下同 `route_id` 的所有记录。

## 3. 标签来源分级（Label Origin Taxonomy）

所有路线 A 数据集与报告强制按 `label_origin` 分层统计，严禁混称“专家共识标签”：

| `label_origin` 编码 | 定义与证据要求 | 允许支撑的科研结论 |
|---|---|---|
| `raw_source_verified` | 直接核查只读原始 Excel 单元格或已批准规范原文行号得到的客观事实、区间关系、条款引用与必要条件集合 | 可支撑时空关联、SQL/KG 事实与多跳、显式条款扩展、可追溯推理主张 |
| `independent_engineering_review` | 至少一位（推荐两位算 κ）未见系统排序/分数的道路工程专业人员对匿名候选池独立判读 | 可支撑案例主观工程参考价值共识结论（未开展外部人工复标前标为 `BLOCKED`） |
| `raw_workbook_proxy_rubric` | 仅依据原表养护前客观多维字段（路面类型、构造物、基层类别、原表等级、病害类别）按独立静态规则生成的分级参考，不使用待测相似度公式、权重、措施或后测指标 | 仅支撑受控探索性对比（报告中显式标注 `exploratory_proxy_verified`） |
| `synthetic_scenario` | 为测试规则边界、缺失、冲突或扰动（T1—T6）构造的受控假设工况 | 仅支撑确定性规则边界、拒答与鲁棒性验证，不冒充真实路段历史统计 |
| `pending` | 仅完成匿名候选池抽取，尚未经人工核实 | 不计入准确率/nDCG 分母，保留待审清单 |

## 4. 统一统计指标与重采样规范

1. **统计基本单位**：以查询问题（Question）为宏平均样本，以独立 `group_id` 为整群 Bootstrap 抽样簇（`repeats=2000`, `seed=42`），输出均值、有效分母 `n`、分组数 `groups`、标准差 `sd` 及百分位 95% CI `[ci_low, ci_high]`。配对比较输出同题差值 `Δ = metric(A) - metric(B)` 的组级 Bootstrap 95% CI。
2. **排序指标**：`Precision@K`、`Recall@K`、`MRR@K`、`nDCG@K`（增益 $2^{\text{rel}}-1$，折损 $\log_2(\text{rank}+1)$，$K \in \{1,3,5,10\}$）。参考正例数为 0 或全部未判定（`U`）时排序指标记为 `null`（N/A），单独统计拒答/空返正确率与未判定返回比例。
3. **分类与状态指标**：四态或五态混淆矩阵、逐类支持度与 F1、等权 `Macro-F1`、关键缺失识别 Recall、错误确认率（参考为 `unknown`/`conflict`/`rejected`/`not_applicable` 却被输出为确定正向结论的比例）。
4. **工程组多样性指标**：`group_recall@10`（命中的相关候选工程组去重数 / 参考相关工程组总数）、独立工程组数 `unique_groups@10`、同组冗余率 $1 - \text{unique\_groups}/\text{returned\_cases}$。
5. **规范证据组指标**：`evidence_group_coverage`（满足的必要证据槽比例，同一槽内等价条款任一命中即满足）、`complete_pass_rate`（全部必要证据槽满足、状态正确且无禁用断言的题占比）、`irrelevant_clause_rate`、版本或范围违规数。
6. **计时规范**：区分冷启动（模型/索引首载）与热查询（索引常驻内存），记录 `P50` 与 `P95` 毫秒耗时、数据库/图谱调用次数及返回字符预算。

## 5. 阶段门禁状态枚举与预注册验收准则

- **`PASS`**：实验流程可复现、硬约束零违背（无数据泄漏、无跨车道强配、无未来回填穿越、无禁用条款入规则、无后测特征入排序），且预注册检验已完成。
- **`NOT_SUPPORTED`**：工程实现与实验过程完整可靠（流程 PASS），但预注册研究假设未获数据支持（如新方法未优于基线或置信区间跨越负值）。如实写入报告与论文，不回调测试集重凑参数。
- **`BLOCKED`**：依赖外部材料（如真正 `JTG 5210-2018` 正本、施工台账可用日期、外部道路工程专家主观复标）而无法计算特定指标；保存完整匿名待审池、脚本与可计算部分指标。
- **`FAIL`**：违背数据只读、泄漏隔离、单位一致性或证据真实性不变量，必须修复后方可继续。
