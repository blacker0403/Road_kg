# Knowledge v4.2 技术索引

## Zero-Daemon Embedded Multimodal Knowledge Foundation

```mermaid
flowchart LR
    DB[("DuckDB · read_only<br/>检测 / 结构 / 交通 / 病害")]
    H2["H2 · 2025<br/>14,090 单元"]
    MD["JTG Markdown<br/>逐字行段"]
    C["Versioned Normative Corpus / Rules<br/>v4.1 · v4.2 (3-tier)"]
    G["Embedded Graph View<br/>映射表 / 条款边 / 规则引用"]
    V["Holistic Semantic View<br/>主结构 / 相交结构 / 时序证据"]
    R["Local MPS RAG<br/>BM25 + FTS5 + BGE-M3 → RRF → 重排"]
    S["K1+ · L1 / L2 / L3<br/>Bel / Pl"]
    P["研究先验<br/>PSSI / RDI / ESAL"]
    O["K2+ · 补测组合 MILP"]
    DB --> G
    MD -->|check_span| C
    C --> G
    G --> V
    H2 --> V
    C -->|approved / opt-in pending| R
    G -->|审核关系| R
    V --> S
    C -->|已审核规则 / 独立建议| S
    V --> P
    P -->|概率与情景| O
    S -->|待核字段| O
```

| 接口 | 版本 / 边界 |
|---|---|
| [语料](../src/pavement_knowledge/knowledge_v4_2/normative_corpus.py) | 2,816 `approved_normative` · 275 `verbatim_verified_pending_human_signoff` · 207 `quarantined` |
| [检索](../src/pavement_knowledge/agent_v6/knowledge_index.py) | 默认 `v4_1` (2,468) · 显式 `v4_2` (2,816) · `include_verbatim_verified_pending=True` (3,091) |
| [语义视图](../src/pavement_knowledge/knowledge_v4_2/holistic_view.py) | segment_id · 方向 × 车道 × 桩号 · 来源记录 ID · 统一 `has_alligator_crack`/`has_non_patch_distress` |
| [逐字核验](../results/research/knowledge_v4_2/normative_corpus_audit.json) | 37 规则 · 44 审核边 · 16 扩展行段 · 0 失配 · 保留 JTG 5210 / 5521 待审状态与 GD-APPENDIX-A-COST 隔离 |
| [运行入口](../scripts/knowledge_v4_2/run_knowledge_v4_2.py) | `--skip-mps` · 抽样种子 42 · CSPRNG 盲评置换 · [清单](../results/research/knowledge_v4_2/manifest.json) |

## 规范效力与研究参数

| knowledge_kind | 作用域 | 原文定位 |
|---|---|---|
| mandatory_normative_rule | 桥面封层、功能性罩面荷载验算 · 隧道功能性罩面、铣刨重铺净空计算（未知相交保留待核） | [JTG 5142-2019 §12.1.4 L2089](<../data/standard/JTG 5142-2019 公路沥青路面养护技术规范.md#L2089>) |
| mandatory_normative_rule | 龟裂破坏处与邻近完好处分别取芯（未完成保持 L2 待核） · 非修补病害预处理 | [JTG 5421-2018 §A.2.7 L961](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L961>) · [§5.5.3 L603](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L603>) |
| mandatory_normative_rule | 交通与轴载调查 · 设计路况数据时限 6 个月 | [JTG 5421-2018 §4.2.3 L292](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L292>) · [§4.3.1 L296](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L296>) |
| advisory_normative_rule | 隧道阻燃、温拌 · 旧水泥路面直接沥青铺装 12 cm 分档建议 | [JTG 5142-2019 §12.4.5 L2181](<../data/standard/JTG 5142-2019 公路沥青路面养护技术规范.md#L2181>) · [§13.0.5 L2197–2203](<../data/standard/JTG 5142-2019 公路沥青路面养护技术规范.md#L2197-L2203>) |
| advisory_normative_rule | 病因假设 · 交通荷载适用条件 · 参考表 5.6.2 基层完整性（`advisory_soft`，不作硬 `NEG`） | [JTG 5421-2018 表5.4.5 L556–565](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L556-L565>) · [表5.5.2-2 L586–601](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L586-L601>) · [§5.6.2 L609](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L609>) · [表5.6.2 L618–623](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L618-L623>) |
| research_prior_or_scenario | RDI 反演均值与峰值系数 1.3 / 1.5 / 2.0 · 无实测车辙深度写入 | [JTG 5210-2018 §7.4.8 L704–718](<../data/standard/JTG 5210-2018 公路技术状况评定标准.md#L704-L718>) · [情景参数](../configs/knowledge_v4_2/knowledge_v4_2.yaml) |
| research_prior_or_scenario | 历史 PSSI ≤2024 · 2025 清洁留出 1,203 条（剔除 70 条广云隔离） · ESAL 低中高 · L2 验收权限为零 | [JTG 5421-2018 §4.2.3 L292](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L292>) · [§4.3.1 L296](<../data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md#L296>) |

## 受控地方工法映射

| [目录工法](../ontology/treatment_taxonomy.yaml) | [筛查类比组](../configs/knowledge_v4_1/knowledge_v4_1.yaml#L90-L93) | 约束 |
|---|---|---|
| UHPP · TRT_UHPP | OGFC-10 · TRT_OGFC_10 | 保留原工法 ID、独立价格与厚度核验 |
| HET-P · TRT_HET_P | OGFC-10 · TRT_OGFC_10 | 同上 |
| 超粘磨耗层 · TRT_ULTRA_BOND_WEARING | 高韧超薄 · TRT_HIGH_TOUGHNESS_ULTRA_THIN | 同上 |

## 实验与产物

| 项目 | 入口 / 结果 |
|---|---|
| P11 · 时空关联 | [原表](../archive/legacy_results/research/spatiotemporal_alignment/method_comparison.csv) · [对账](../results/research/knowledge_v4_2/archived_p11_p13_reconciliation.json) |
| P13 · 案例检索 | [代理标签对照](../archive/legacy_results/research/case_retrieval/ranker_comparison.csv) · [对账](../results/research/knowledge_v4_2/archived_p11_p13_reconciliation.json) |
| Exp-K1+ | [筛查与公理](../results/research/knowledge_v4_2/exp_k1_plus.json) · [预防](../results/research/knowledge_v4_2/exp_k1_plus_preventive.csv) · [修复复核](../results/research/knowledge_v4_2/exp_k1_plus_rehab.csv)（分列触发 / 非否决待核） |
| Exp-K2+ | [校准与补测](../results/research/knowledge_v4_2/exp_k2_plus.json) · [预算前沿](../results/research/knowledge_v4_2/exp_k2_plus_frontier.csv)（2025 H2 清洁留出 1,203 条） |
| Exp-K3a | [四臂对照](../results/research/knowledge_v4_2/exp_k3a_pcst_fair_ablation.json) · [逐题](../results/research/knowledge_v4_2/exp_k3a_pcst_fair_ablation.csv) |
| Exp-K3b | [九组检索](../results/research/knowledge_v4_2/exp_k3b_corpus_retrieval.json) · [逐题](../results/research/knowledge_v4_2/exp_k3b_corpus_retrieval.csv)（3 语料臂 × 3 模式 · 4 隔离探针） |
| 路网实证 | [路线年度](../results/research/knowledge_v4_2/network_age_condition_profile.csv) · [修补剪刀差](../results/research/knowledge_v4_2/patch_scissor_gap_analysis.csv) · [结构与病害](../results/research/knowledge_v4_2/base_distress_crosstab.csv) · [冲突](../results/research/knowledge_v4_2/data_conflicts_anatomy.csv) |
| 三代规范 | [逐单元对照](../results/research/knowledge_v4_2/spec_evolution_2019_2021_2026.csv) · [2026 表5.3.2-1 L422–432](<../data/standard/JTG_T 5310-2026 公路养护决策技术规范.md#L422-L432>) · [ESAL](../results/research/knowledge_v4_2/esal_route_summary.csv) |
| Track A · 历史空白母版 | [v4 / v4.1](../results/research/thesis_evaluation_v3/blind_pack/track_a_normative_voi_blind.xlsx)（保持原封） |
| Track A-v4.2 · 独立空白母版 | [v4.1 / v4.2 R1](../results/research/knowledge_v4_2/blind_pack_v4_2_r1/track_a_v4_2_holistic_blind.xlsx) · [规程](../results/research/knowledge_v4_2/blind_pack_v4_2_r1/expert_blind_review_protocol_v4_2.md) · [评分入口](../scripts/knowledge_v4_2/score_blind_review_v4_2.py)（旧 `blind_pack_v4_2/` 留档不动） |
| 汇总 | [数表](../results/research/knowledge_v4_2/knowledge_v4_2_report.md) · [PNG / SVG](../results/research/knowledge_v4_2/figures/) |

## 配套数据与图件

| 标识 | 数据 / 图件 |
|---|---|
| D · 路网实证 | [分母与口径](../results/research/knowledge_v4_2/empirical_profile_summary.json) · [图 1 PNG](../results/research/knowledge_v4_2/figures/fig_k42_1_empirical_network_profile.png) · [SVG](../results/research/knowledge_v4_2/figures/fig_k42_1_empirical_network_profile.svg) |
| D · 工法条件 / 需求 / 轴载 | [图 2 PNG](../results/research/knowledge_v4_2/figures/fig_k42_2_spec_evolution_and_esal.png) · [SVG](../results/research/knowledge_v4_2/figures/fig_k42_2_spec_evolution_and_esal.svg) |
| K1+ / K2+ | [敏感性](../results/research/knowledge_v4_2/exp_k1_plus_sensitivity.csv) · [图 3 PNG](../results/research/knowledge_v4_2/figures/fig_k42_3_holistic_screening_and_voi.png) · [SVG](../results/research/knowledge_v4_2/figures/fig_k42_3_holistic_screening_and_voi.svg) |
| K2+ · 研究情景 | [峰均比](../results/research/knowledge_v4_2/exp_k2_plus_rho_sensitivity.csv) · [可选包](../results/research/knowledge_v4_2/exp_k2_plus_optional_packages.csv) · [预算变化](../results/research/knowledge_v4_2/exp_k2_plus_budget_shift.csv) · [补测明细](../results/research/knowledge_v4_2/exp_k2_plus_orders.csv) |
| K3a / K3b | [图 4 PNG](../results/research/knowledge_v4_2/figures/fig_k42_4_pcst_fair_ablation_and_corpus.png) · [SVG](../results/research/knowledge_v4_2/figures/fig_k42_4_pcst_fair_ablation_and_corpus.svg) |
| E · Track A-v4.2 R1 | [空白 CSV](../results/research/knowledge_v4_2/blind_pack_v4_2_r1/track_a_v4_2_holistic_blind.csv) · [登记回执](../results/research/knowledge_v4_2/blind_pack_v4_2_r1/blind_registration_v4_2.json) · 36 对 × 2 方案 × 3 维度 · 1–5 整数 |
