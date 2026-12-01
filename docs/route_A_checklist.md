# 路线 A（P10—P17）详细开发与科研工作清单

> 依据：[docs/route_A_P10-P17_design.md](route_A_P10-P17_design.md) 与根目录 [AGENTS.md](../AGENTS.md)。  
> 准则：所有勾选均须对应真实落盘产物与测试运行；涉及外部专家复标、缺失正本规范或施工台账可用日期的事项显式标记 `[BLOCKED]`，绝不虚构完成。

## P10 科研基线冻结与独立评价协议
- [x] 核查仓库全部文档、配置、本体、源代码与 P0—P9 历史结果，确认 `.git` 状态并建立 SHA-256 基线快照清单（`results/route_a/p10/baseline_manifest.json`）。
- [x] 梳理已完成能力与待补科研工作矩阵，登记交接摘要与实际仓库细微差异（`results/route_a/p10/capability_gap_matrix.md`）。
- [x] 在隔离输出下复核 P8 离线指标重算、P9 缺陷回归与全量现有测试（74 项），确保旧目录（`results/evaluation`、`results/delivery`）字节级未改动（`results/route_a/p10/reproduction_report.md`）。
- [x] 冻结独立评价协议（[route_A_evaluation_protocol.md](route_A_evaluation_protocol.md)）、标注手册（[route_A_annotation_guidelines.md](route_A_annotation_guidelines.md)）、预注册配置（`configs/route_a/protocol.yaml`）及 P8 近重复排除表（`data/benchmark/route_a/p8_exclusion_registry.json`）。
- [x] 完成外部待补资料与审核请求清单（`results/route_a/p10/external_material_requests.md`）。
- [x] 运行 32 道仅开发集（`dev`）多源关联先导实验（覆盖检测→结构、检测→交通/MQI、检测→养护事件、历年检测），验证原表独立核查契约与指标流水线（`results/route_a/p10/pilot_observations.jsonl`）。

## P11 多源时空关联专项研究（RQ1）
- [x] 复用 `alignment/spatial.py` 与 `alignment/temporal.py`，实现 `E1-0`（精确桩号+同年度）、`E1-1`（最近桩号，开发集选定距离阈值）、`E1-2`（区间重叠）、`E1-3`（+方向兼容）、`E1-4`（+车道与粒度约束）、`E1-5`（+类型特定时间语义、冲突与可用性门控）及统一时间条件单因素消融。
- [x] 构建 300 道分层关联评价集（检测→结构 70、检测→交通/MQI 60、检测→养护事件 90、历年可比检测 80；严格按 `dev`/`test` 路段与空间块隔离，区分自然随机样本与困难边界样本），全部候选回查原表定位（`data/benchmark/route_a/p11_alignment_benchmark.jsonl`）。
- [x] 输出 `accepted` micro/macro P/R/F1、五态 Macro-F1、跨方向/跨车道错配率、时间误关联率、漏配率、冲突识别 F1 及组级 Bootstrap 95% CI（`results/route_a/p11/`）。
- [x] 生成方法对比图、错配分类图、覆盖率—召回权衡图及不少于 3 个原表单元格核查错例分析。

## P12 知识图谱表达与确定性知识派生（RQ2）
- [x] 审计 23 类实体、31 类关系与 `Q01`—`Q14` 模板，建立能力问题分类并区分“原始事实缺失 / 图谱投影缺失 / 查询截断未返回”。
- [x] 建立派生规则注册表（`ontology/rules/derived_knowledge_rules.yaml`）与确定性推理器（`DK01` 可比观测、`DK02` 观测变化、`DK03` 重复病害、`DK04` 新记录病害、`DK05` 期间事件候选、`DK06` 记录冲突、`DK07` 规范信息缺口），严格保留前提 ID、源 ID、单位与双时钟门控。
- [x] 实现 DuckDB SQL 与 Neo4j Cypher 等信息量查询集及文本基线对照（`E2-0` BM25、`E2-1` Dense、`E2-2` Hybrid、`E2-3` SQL、`E2-4` Cypher、`E2-5` Cypher+DK、`E2-6` SQL+DK、`E2-7` 多源服务）。
- [x] 在多跳题与派生题（含正例、反例、缺失、冲突、严格历史阻断）上评测路径命中、结论 P/R/F1、状态 Macro-F1、100% 证据可追溯率及 P50/P95 延迟（`results/route_a/p12/`）。

## P13 两级养护案例检索方法深化（RQ3）
- [x] 审计父/子案例、候选工程组、空间块与养护前特征隔离，验证排序零后测特征泄漏。
- [x] 抽取 50 道查询案例（与 P16 共用分层划分），合并多方法 Top-K 与困难/随机候选生成匿名盲审候选池（`results/route_a/p13/labeling_pool.jsonl`）。
- [x] 分层保存原表客观多维代理参考（`raw_workbook_proxy_rubric`）与待外部道路工程专家复标队列（`[BLOCKED: independent_engineering_review]`）。
- [x] 实现 `E3-0`（单一 PCI/PQI）、`E3-1`（标准化数值/Gower 距离）、`E3-2`（养护前文本向量）、`E3-3`（六维无覆盖惩罚无去重）、`E3-4`（+覆盖修正）、`E3-5`（+硬去重默认基线）、`E3-6`（+任务相关权重）、`E3-7`（+MMR 多样性排序）及 `固定权重+MMR`、$\alpha$/阈值敏感性。
- [x] 输出 nDCG@5/10、工程组 Recall@10、同组冗余率、Pareto 权衡图、缺失退化曲线及评分分解（`results/route_a/p13/`）。

## P14 规范知识关系与检索深化（RQ4）
- [x] 复核冻结语料的 9 份资料、2,675 条款及 4,001 索引块。误标农村公路文件与待审附录保持隔离。另取得交通运输部 `JTG 5210-2018` 中文正本，已核验封面及 56 页文件哈希，OCR 正文与适用范围审核后另建版本。
- [x] 继承条款关系 Schema，导出 735 条可追溯候选及人工待审表。依预注册要求，缺独立审核凭据的关系不启用，已在 Neo4j 暂挂此前导入的 701 条关系。
- [ ] `[BLOCKED]` 独立人工原文抽核、启用合格关系并在未接触题上验证。已提供含原文摘要指纹的逐条待审队列。
- [x] 补齐每跳审核状态复验与 6,000 字共同预算。保留 P14 原始结果并另存 40 题、6 方法的修正回归记录，版本范围与预算违规均为 0。详见 `results/route_a/p14/resumed/`。

## P15 问题驱动的自适应多源知识融合（RQ5）
- [x] 继承确定性路由草稿，将触发词接入配置，输出任务通道、子问题和前件核查。受支持的明确指标比较用原表观测核实，复杂或未知前件保留条件性结果。
- [x] 知识上下文增加可选 `fixed`、`adaptive` 策略，提供统一证据键、冲突组、规则依据配额以及 `route_trace`。旧接口默认策略通过回归。
- [x] 运行 E5-0 至 E5-6 对照和模块消融。59 道开发题产生 555 条观察，复跑零执行错误。等信息量 SQL/Cypher 参见 P12，综合 SQL 替代结果单列探索。指标、配对区间和科研图保存于 `results/route_a/p15/`。
- [ ] `[BLOCKED]` 在新封存并独立审核的综合题上完成 RQ5 正式检验。

## P16 独立 Benchmark 与可信性评价（RQ6）
- [x] 登记 300 道题，200 道继承专项题用于回归，100 道新题的字面答案先读原表后封存。新题测试 70 道，覆盖单事实、回顾性年度值和 PSSI 空白。独立现场冲突真值保持待补。
- [x] 冻结回归配置和输入哈希，执行 111 道继承测试题的融合对照、22 道派生回归及组级配对 Bootstrap。报告声明分组键检查与实际正例条款重叠，保留协议缺口。
- [ ] `[BLOCKED]` 对未接触的综合评价题完成盲审、语义近重复排除及一次性正式主比较。已知题复跑与新原表字面核查分别计量。
- [x] 在隔离输入和索引上执行 T1—T6，共 497 条观察。修复两项严格时间边界漏拦并存档修复前记录。另执行 22 道条件题 × 3 种策略，对外保护旧引擎未核实的条件结论。
- [x] 输出 `validation_report.md`、`blockers.md`、逐题数据、运行配置和科研图表（`results/route_a/p16/`）。

## P17 科研成果整理与可复现交付
- [x] 输出主张—证据矩阵，区分 `supported`、`not_supported`、`exploratory`、`blocked`，按本次审计纠正继承报告的证据口径。
- [x] 整理第 1—7 章支撑、科研图表与 3 组真实工程查询（含新博 K885+800 回顾性信息不足及严格历史拒绝）。
- [x] 输出研究摘要、复现、边界、交接及最终版本文件，回放旧 14 项 API 与 34 个 Demo 资源，保存全量测试日志，更新 `PROJECT_CONTEXT.md` 和进度文档。
