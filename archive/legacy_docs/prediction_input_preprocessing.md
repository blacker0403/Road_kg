# 高速公路路面性能预测层：全链路输入数据预处理说明

> 适用范围：知识层（P1 清洗标准化 `0.2.0-p1p2`、P2 时空关联）至性能预测层（`Pred-S0` 面板构建、`Pred-S1`–`Pred-S3` 各模型族入模预处理、`Pred-S4` 运营快照与在线推演）
> 权威事实库：`databases/pavement_knowledge.duckdb` ｜ 预测面板：`data/prediction/asphalt_panel_v1.parquet` ｜ 规范配置：[standardization.yaml](file:///Users/hut/project/Road_kg/configs/standardization.yaml) · [dataset_v1.yaml](file:///Users/hut/project/Road_kg/configs/prediction/dataset_v1.yaml)

本文档完整说明本项目从 **127 份原始 Excel 工程资料** 出发，经由 **第 1 层（P1 数据清洗与标准化）**、**第 2 层（P2 时空对齐与 Pred-S0 因果预测面板构建）**、**第 3 层（按模型族区分的入模特征变换）**，直至 **第 4 层（Pred-S4 运营快照与在线情景推演实时重算）** 的全部输入数据预处理规则、因果防泄漏边界、异常/缺失处置机制与真实数据统计。

---

## 1. 全链路预处理漏斗总览

项目严格遵守“**原始文件只读、DuckDB 为单一结构化事实权威来源、预测层只读消费事实库、禁止回写实测事实、2024→2025 测试集训练期封存**”五项工程原则。四层预处理的数据流向如下：

```mermaid
flowchart TD
    A["原始工程资料<br/>127 份 Excel / 136,370 原始数据行<br/>7 条管养高速 · 448.382 km · 2020–2025"] --> B

    subgraph L1["第 1 层：P1 清洗与标准化 (parsers.py / pipeline.py)"]
        B["字段映射与半开区间解析 [start, end)<br/>主表标准化与 5 类 866 条冲突显式登记"]
        B --> C["DuckDB 权威事实库<br/>inspections: 134,714 | distress_records: 33,532<br/>pavement_structures: 1,175 | traffic_records: 474<br/>maintenance_events: 771 (来源 28,003 -> 观测 4,154)"]
    end

    C --> D

    subgraph L2["第 2 层：P2 时空对齐与 Pred-S0 因果面板 (spatial.py / panel_builder.py / case_priors.py)"]
        D["P2 标准百米参考网格与四表映射<br/>segment_master: 14,832 (规范 14,824 / 非规范 8)<br/>精确车道沥青 PQI/PCI 映射: 128,292 行"]
        D --> E["规范网格 + coverage >= 0.80 + 优先级去重<br/>剔除非规范 24 + 低覆盖 24 + 重复表 59,974<br/>独立路段-年观测: 68,270 条"]
        E --> F["连续跨年 (t -> t+1) + 年度因果截断 + K1/K2 特征工程<br/>asphalt_panel_v1.parquet: 53,490 过渡 × 179 列<br/>full_5: 40,567 | pci_fallback: 12,923<br/>train: 30,078 / val: 11,706 / test: 11,706"]
    end

    F --> G1
    F --> G2
    F --> G3
    E --> H1

    subgraph L3["第 3 层：按模型族区分的入模预处理"]
        G1["M0 基线 (baselines.py)<br/>M0a: 无特征残差=0<br/>M0b: 龄期分箱[5,10,15,20]×主车道分层均值<br/>M0c: 中位数填补+缺失指示+Z-score+OneHot -> Ridge"]
        G2["M1 GBDT (gbdt_dual_mode.py)<br/>严格按模式隔离特征列 (115 / 63 列)<br/>CatBoost: 原生 NaN(Min) + '<missing>' 类别<br/>HistGBDT: 前置过滤 100% 全空横向列"]
        G3["M2/M3 神经 (kg_stmtn.py)<br/>NeuralFeaturePreprocessor<br/>9 列 log1p | 606 行异常交通置 NaN<br/>序列 (B,3,10) + 空间/先验门控缺失掩码<br/>训练集观测值 Z-score + 内折重算 K2 先验"]
    end

    subgraph L4["第 4 层：Pred-S4 运营快照与实时推演 (package_pred_s4_delivery.py / service.py)"]
        H1["离线运营与历史未评快照<br/>operational_2025: 14,744 单元 (full_5 8,925 / fallback 5,819)<br/>unscored_historical_2023: 36 单元"]
        H1 --> H2["在线情景推演 (_scenario)<br/>overrides / force_mode 触发实时重算:<br/>趋势、滚动min/std、空间残差、patch_gap、K2 先验"]
    end
```

### 端到端样本量转化漏斗

| 阶段 | 处理对象 | 输入规模 | 过滤 / 归并动作与数量 | 输出规模 | 关键源码与文档 |
|---|---|---|---|---|---|
| **P1** | 原始 Excel 全量数据行 | `136,370` 行（`127` 份 Excel） | 表头映射与溯源登记；按表型拆分；保留冲突而不强行删改 | `source_records` `136,370`、`inspections` `134,714`、`distress_records` `33,532`、`pavement_structures` `1,175`、`traffic_records` `474`、`data_conflicts` `866` | [parsers.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/preprocessing/parsers.py)、[pipeline.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/preprocessing/pipeline.py) |
| **P1 养护** | 评定表 D 列养护文本 | `28,003` 条源记录（含 `1,242` 跨期回填） | 按路线/粒度/方向/车道/桩号/标注年/措施名跨表去重；相邻/重叠归并候选事件 | `maintenance_observations` `4,154` 条 → `maintenance_events` `771` 个（含 `9` 对冲突共 `18` 条） | [standardization.yaml](file:///Users/hut/project/Road_kg/configs/standardization.yaml) |
| **P2 对齐** | 百米参考网格与多源空间关联 | 7 路全线区间（`448.382 km`） | 半开区间 `[start, end)` 求交；严格分方向与分车道匹配；隔离广云替代分段 `8` 个 | `segment_master` `14,832` 单元；检测映射 `213,908`、结构 `16,851`、交通 `96,662`、养护 `6,272` | [spatial.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/alignment/spatial.py)、[temporal.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/alignment/temporal.py) |
| **Pred-S0 选样** | 沥青精确车道 `PQI`/`asphalt_PCI` 映射 | `128,292` 条映射（2020–2025） | 剔除非规范网格 `24` 条、coverage `< 0.80` `24` 条、同单元-年竞争重复表 `59,974` 条 | `68,270` 条独立路段-年观测（`segment_trajectories_2020_2025` 全口径） | [panel_builder.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/panel_builder.py#L96-L137) |
| **Pred-S0 面板** | 跨年连续观测配对 $(t, t+1)$ | `68,270` 条（基准年 2020–2024） | 内连接 $(t, t+1)$ 构造单年过渡（较未过滤基准剔除 `16` 条跨界重复对）；23 项零泄漏审计 | **`53,490` 条过渡 × `179` 列**（`train` `30,078` / `val` `11,706` / `test` `11,706`） | [panel_builder.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/panel_builder.py#L422-L567)、[panel_manifest_v1.json](file:///Users/hut/project/Road_kg/data/prediction/panel_manifest_v1.json) |
| **Pred-S4 快照** | 无次年标签的运营与历史基准单元 | `68,270` 条独立观测（2023–2025） | 保留 2025 全量 + 2023/2024 缺次年单元；与锁定面板严格互斥 | `operational_2025`: `14,744` 行；`unscored_historical_2023`: `36` 行；`2024`: `0` 行 | [package_pred_s4_delivery.py](file:///Users/hut/project/Road_kg/scripts/prediction/package_pred_s4_delivery.py#L281-L400) |

---

## 2. 第 1 层：上游原始工程资料清洗与标准化（P1）

所有 P1 规则由 [standardization.yaml](file:///Users/hut/project/Road_kg/configs/standardization.yaml) 与 [field_mapping.yaml](file:///Users/hut/project/Road_kg/configs/field_mapping.yaml) 配置驱动，数据字典定义见 [data_dictionary.md](file:///Users/hut/project/Road_kg/docs/data_dictionary.md)。

### 2.1 管养路段主键化与全量溯源
- **禁止仅按路线编号合并**：七条高速中的 `S14` 分属两个独立管养区段，必须拆分为 `S14_XINYANG_EAST`（新阳东 S14）与 `S14_XINYANG_WEST`（新阳西 S14）；`云罗` 拆分为 `S51_YUNLUO` 与 `G2518_YUNLUO`，其余为 `G80_GUANGYUN`、`G0422_XINBO`、`S6_HEHUIGUAN`，合计 `7` 条独立路段、登记里程 `448.382 km`。
- **全量溯源键**：127 份原始 Excel 的 `136,370` 条数据行全部登记于 `source_records`，通过 `source_record_id`、文件 SHA-256 与单元格定位符 `source_locator` 双向关联每条结构化事实。

### 2.2 桩号解析与半开区间约定
- 由 [parsers.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/preprocessing/parsers.py#L72-L160) 的 `parse_stake_to_meters` 和 `normalize_stake_interval` 将 `K52+373`、`ZK307+683.5` 或纯数值统一换算为米（`float`）。
- 强制归一化为升序**半开区间** `[start_stake_m, end_stake_m)`：
  - 若原始起止桩号倒置，自动交换并打上 `reversed_stake_bounds_normalized` 标记；
  - 若存在长链/短链/断链括号标注或米偏移 $\ge 1000\text{ m}$，保留 `chainage_flag` 与注释原文；
  - 若 `|computed_length_m - reported_length_m| > 1.0 m`，保留原值并记录 `length_mismatch` 异常标记。

### 2.3 检测表分域与双 PCI 口径隔离
- `inspections` 表共 `134,714` 条，严格按来源表类型与路面类型分域：
  - `PQI` 表：沥青 `59,974` 条（其中 `rqi` 非空 `50,524` 条）、水泥 `372` 条；
  - `asphalt_PCI` 明细表：`68,270` 条；`cement_PCI` 明细表：`372` 条；
  - `MQI` 表（方向级、无车道）：沥青 `5,702` 条、水泥 `24` 条。
- **严禁合并不同 PCI 口径**：`pci_standard` / `dr_standard_pct`（规范口径）与 `pci_repaired` / `dr_repaired_pct`（修补折减口径）独立存储；沥青与水泥病害体系完全隔离。
- **双时间状态标记**：原始年度评定表仅提供 `evaluation_year`（2020–2025），无具体检测月日与平台入档日期，统一记 `date_precision = 'year_only'`、`available_time_status = 'unknown_retrospective'`。

### 2.4 病害明细与修补痕迹区分
- `distress_records` 共 `33,532` 条，其中沥青 `32,990` 条、水泥 `542` 条。
- **修补痕迹 ≠ 有日期养护事件**：沥青正值记录中，`25,288` 条为条状/块状修补检测痕（`is_patch_trace = True`），`7,697` 条为实测正值病害（`value_state = 'measured_positive'` & `is_patch_trace = False`），另有 `5` 条为实测零值（`measured_zero`）。
- 从表头动态读取规范权重 `norm_weight` 与修补权重 `repaired_weight`，计算 `weighted_damage_norm_m2 = measured_value × norm_weight`；并在 `inspections` 中用 `distress_observation_status` 五态明确区分「实测有病害 / 仅修补痕迹 / 实测无病害 / 未检 / 非明细表」。

### 2.5 路面结构解析与厚度矛盾保留
- `pavement_structures` 共 `1,175` 个方向级构造物区间（沥青 `1,171`、水泥 `4`），`structure_layers` 共 `5,084` 个自上而下结构层（支持逗号分隔的倒装复合底基层拆解为多个子层）。
- 当原表表面层报告厚度与子层解析厚度之和差值超过 `thickness_sum_tolerance_cm = 0.05 cm` 时，置 `has_thickness_conflict = True`（共 `214` 条沥青结构区间，例如河惠莞桥梁表报 `9.0 cm` vs 子层 `4.5 + 5.5 = 10.0 cm`），**双口径同时保留**，不私自覆写，且标记 `effective_time_status = 'unknown'`。

### 2.6 交通量权威来源与极端值标记
- `traffic_records` 共 `474` 条，**仅采信 6 份《路面交通流量.xlsx》**，禁止混用评定表内嵌快照列。
- 严格保留 `veh/day`（自然交通量），不擅自折算为分车道流量或当量标准轴载 ESAL；并明确记录空间粒度：
  - `toll_section_direction`（收费站区间分向）：`448` 条（其中 `2` 条标异常）；
  - `full_corridor_shared_summary`（全线分年度均值，见于新阳东/西 2017–2023 年）：`26` 条（其中 `24` 条标质量旗标）。
- 对超过 `extreme_natural_traffic_veh_per_day = 40,000.0 veh/day` 的记录标记 `suspected_outlier_extreme_volume`：
  - `TRF_00028`：`G2518_YUNLUO` 2022 年上行 `44,345.0 veh/day`；
  - `TRF_00032`：`G2518_YUNLUO` 2022 年下行 `59,201.0 veh/day`；
  - **P1 阶段原值保留不删除**，由下游 `K2` 与神经预处理层按旗标掩蔽处理。

### 2.7 养护标注去重、跨期回填识别与五大冲突登记
- **养护标注三级治理**：
  1. `maintenance_observation_sources`（`28,003` 条）：识别在更早年份评定表 D 列中出现未来养护年份的跨期回填记录（`is_backfilled_into_earlier_table = True` 共 `1,242` 条，非回填 `26,761` 条）；
  2. `maintenance_observations`（`4,154` 条）：按 `(route_id, spatial_granularity, direction_code, lane_code, start_stake_m, end_stake_m, reported_year, raw_measure_name)` 去重；
  3. `maintenance_events`（`771` 个候选事件）：仅对同路段、同粒度、同方向、同车道、同标注年、同措施的**空间相邻或重叠**单元归并；其中 `753` 个为 `reported`，`18` 个为 `conflict`（`9` 对同一区间连续两年标注相同措施的年份冲突事件，如新博 2024/2025 UHPP、新阳东 2022/2023 Novachip）；
  4. **状态边界**：空白养护历史与空白全线大修年一律编码为 `'unknown'`（严禁视为未养护）；`4cmGAC-16` 保持 `review_status = 'pending_review'`。
- **P1 冲突集中登记表（`data_conflicts`，共 `866` 条）**：

| 冲突类别 | 记录数 | 典型案例 | 预处理处置原则 |
|---|---|---|---|
| `direction_label_conflict` | `640` | 河惠莞 S6 2021 年 MQI 同桩号 `[215371, 216000)` 重复标注 `上行` | 双记录保留并标记方向冲突，不强行指派方向（预测层因只选 `exact_lane` 自动隔离 MQI） |
| `structure_thickness_conflict` | `214` | 河惠莞 S6 桥梁 `surface_reported=9.0cm` vs 子层之和 `10.0cm` | 同时保留报告汇总厚度与逐层解析厚度，将 `has_thickness_conflict` 布尔旗标入模 |
| `maintenance_event_year_conflict` | `9`（对应 `18` 事件） | `MEVT_00001\|MEVT_00005`（同一区间连年标注 2024/2025） | 保留双方候选事件，严禁二选一裁决；在面板中单列冲突特征与时间门控 |
| `traffic_volume_extreme_outlier` | `2` | `TRF_00028` (`44,345`)、`TRF_00032` (`59,201`) | 保留原值，打质量旗标，供 K2 与神经网络显式掩蔽 |
| `indicator_out_of_range` | `1` | `INSP_000747` (`TCI = -7.14` 超出 `[0.0, 100.0]`) | 保留原值并标注异常旗标，避免静默裁剪 |

---

## 3. 第 2 层：P2 多源时空对齐与 Pred-S0 因果预测面板构建

### 3.1 P2 标准百米参考网格与四类空间映射
- **参考网格 `segment_master`（`14,832` 个单元）**：
  - `14,774` 个规范标准 100m 单元（`is_canonical_non_overlapping_grid=True, is_standard_100m=True`）；
  - `50` 个规范边界短/长单元（如匝道端头或路线终点非整百米段）；
  - `8` 个非规范替代分段（`G80_GUANGYUN` 2021–2023 年 `53200–53317` 与 `53317–53400` 历史局部改桩号区间，用于避免全线覆盖分母超过 100%）。
  - 另有 `8,962` 个单元标记 `is_common_ab_comparable_set`（各路段历年共同覆盖的 A/B 主行车道子集）。
- **半开区间交集与兼容门控**（[spatial.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/alignment/spatial.py#L27-L174)）：
  - `compute_half_open_overlap` 严格按 $\max(0, \min(e_t, e_s) - \max(s_t, s_s))$ 计算交集，仅端点相接（`eps = 1e-6 m`）重合度记为 `0`；
  - `check_spatial_compatibility` 拒绝跨路线、跨方向、跨车道匹配；无车道列（MQI、结构、交通、方向级养护）仅生成方向级关联或候选；
  - `aggregate_length_weighted_indicator` 仅允许对评分/厚度等**强度量**做长度加权平均，若存在切片重叠导致覆盖之和超过并集长度则直接报错，且严禁对病害面积/个数等**广延量**做长度切分或均值摊派；
  - 四张空间映射表规模：`segment_inspection_mapping` `213,908`（其中 `exact_lane_interval` `128,988`、`direction_level_mqi_candidate` `72,616`、`direction_conflict_ambiguous_candidate` `12,160`、`cross_year_shifted_lane_overlap` `144`）、`segment_structure_mapping` `16,851`、`segment_traffic_mapping` `96,662`、`segment_maintenance_mapping` `6,272`（精确/包含车道 `3,993` + 方向未知车道候选 `2,279`）；
  - 时序关系表（[temporal.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/alignment/temporal.py#L23-L50)）：同年检测与同年养护无法分清先后时一律置 `same_year_order_status = 'same_year_order_unknown'`。

### 3.2 Pred-S0 样本筛选与确定性去重
由 [panel_builder.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/panel_builder.py#L96-L141) 在 `read_only=True` 模式下从 DuckDB 提取：
1. **初始范围（`INSPECTION_MATCHES_SQL`）**：限定 `pavement_type = 'asphalt'`、`source_table_type IN ('PQI', 'asphalt_PCI')`、`lane_compatibility = 'exact_lane'`、年份 `2020–2025`，共 **`128,292` 条**映射记录。
2. **两级空间过滤（`_select_annual_inspections`）**：
   - `is_canonical_non_overlapping_grid == True`：剔除广云 G80 `53200–53317` 上/下行 A/B/C/D 4 车道的 **`24` 条**非规范映射；
   - `inspection_coverage_ratio >= 0.80`：剔除低覆盖残段 **`24` 条**映射，剩余 `128,244` 条候选。
3. **两级确定性优先去重**：
   - 排序键：`inspection_coverage_ratio DESC` → `(match_method == 'exact_lane_interval') DESC` → `(source_table_type == 'PQI') DESC` → `source_coverage_ratio DESC` → `segment_id ASC, inspection_id ASC, seg_insp_map_id ASC`；
   - 第一级按 `(source_record_id, evaluation_year)` 去重（防止一条偏置原始检测重复落入两个邻接单元，剔除 `0` 条）；
   - 第二级按 `(segment_id, evaluation_year)` 去重（优选完整的 `PQI` 汇总记录胜出，保留同单元同年度的 `asphalt_PCI` 供后续 `CONTEXT_SQL` 提取病害/修补明细），剔除 **`59,974` 条**竞争映射；
   - 最终得到 **`68,270` 条独立 `(segment_id, evaluation_year)` 观测**（对应 `panel_manifest_v1.json`）。
4. **单年过渡配对**：按 `(segment_id, evaluation_year)` 与 `(segment_id, evaluation_year - 1)` 内连接生成 $(t \to t+1)$ 过渡样本 **`53,490` 条 × `179` 列**（含 `184` 条规范非整百米边界单元；相比过滤前的旧映射，在 2021 与 2022 基准年各剔除 `8` 条、共 `16` 条跨界重复对）。

### 3.3 以 `as_of_year = t` 为界的因果特征工程

特征共划分 `base`、`k1`、`k2` 三组，由 `feature_columns()` 硬断言排除一切以 `eval_only_`、`target_`、`delta_` 开头及 `eval_target_full_5` 标签列。

1. **Base 时序与基础特征组**（`full_5`: `46` 列 / `pci_fallback`: `14` 列）：
   - `6` 项上下文：`lane_code`、`is_main_driving_lane`（`lane_code ∈ {'A','B'}`）、`direction_code`、`segment_length_m`、`is_standard_100m`、`history_years_count_le_t`（累计至 `t` 年有效观测年数）；
   - 基准年指标 `{k}_t` 及可用性布尔掩码 `mask_{short}_t`；
   - `_add_history` 按**精确日历年**连接 `t - 1` 与 `t - 2`（不把断档前两年的观测当作连续 `t-1`），计算 1 年差分 `{k}_delta_prev_1y = y_t - y_{t-1}`、2 年斜率 `{k}_slope_prev_2y = (y_t - y_{t-2}) / 2`，以及截至 `t` 年的扩展窗口历史极值 `{k}_rolling_min_le_t` 和总体标准差 `{k}_rolling_std_le_t`（`ddof=0`），并收集因果历史来源键列表 `history_source_record_ids_le_t`。

2. **K1 工程上下文特征组**（双模式共享 `38` 列，由 `CONTEXT_SQL` 在 SQL 层强制截断）：
   - **病害与修补痕迹**：左连接同单元同年度最优 `asphalt_PCI` 明细（优先高覆盖、精确区间与互链 `paired_pqi_inspection_id`），聚合正值 `distress_records` 得到 `distress_item_count_t`、`weighted_damage_norm_m2_t`、`damage_density_pct_t = 100 × weighted_damage / inspected_area_m2`、结构性/龟裂/纵横向/变形/松散表面 `4` 类计数及龟裂标志 `distress_alligator_flag_t`；同时纳入 `patch_trace_item_count_t`、`dr_standard_pct_t`、`patch_gap_t = pci_repaired_t - pci_standard_t`（修补折减增益差）、`pssi_t` 及 `mask_pssi_t`。
   - **路面结构上下文**：在 `segment_structure_mapping`（`coverage_ratio > 0` 且 `pavement_type='asphalt'`）上对 `surface/base/cushion/total_thickness_cm` 计算覆盖率加权均值；按最大覆盖率取主结构 `structure_category`、`base_category`、`wearing_material_family`、`has_modified_binder`；取 `bool_or(has_thickness_conflict)`（面板 `3,948` 行含结构厚度矛盾）。
   - **年度截断交通与路龄设计参数**：筛选 `t.traffic_year <= b.evaluation_year` 取最新可用年份（`ORDER BY t.traffic_year DESC, (granularity='toll_section_direction') DESC, m.coverage_ratio DESC`），衍生 `traffic_lag_years = t - traffic_year`、`traffic_source_granularity`、`traffic_has_quality_flag`、`traffic_is_suspected_outlier`（面板 `606` 行）与 `traffic_confidence_status`；另计算运营龄期 `service_age_years = t - opening_year` 与 `design_deflection_001mm`。
   - **因果养护历史 vs 事后评估旗标严格分离**：
     - 入模特征严格过滤 `NOT is_backfilled_into_earlier_table AND source_eval_year >= reported_year` 取得每条养护事件在评定表上的**最早非回填证据年** `first_evidence_year`；仅当 `reported_year <= t AND first_evidence_year <= t` 时才纳入特征统计；对于 `maintenance_event_year_conflict`，必须冲突双方均已有 `<= t` 的非回填证据且冲突年 `first_conflict_year <= t` 方记 `has_maint_conflict_le_t = True`（面板 `60` 行）；
     - 区分精确车道养护（`prior_maint_count_lt_t`、`years_since_prior_maint_lt_t`、`has_same_year_t_maint`）与方向级未知车道候选（`prior_direction_candidate_maint_count_lt_t`、`has_same_year_t_direction_candidate_maint`）；
     - 跨 `t` 或 `t+1` 的所有养护标志（含未知先后与未来年 `t+1`）全部命名为 `eval_only_has_t_or_t1_*`，仅用于事后划分**自然演变样本**（`48,671` 条）与**养护介入期间样本**（`4,819` 条），严禁入模。

3. **K2 空间结构门控邻域与历史案例先验组**（`full_5`: `31` 列 / `pci_fallback`: `11` 列）：
   - **纵向结构门控邻域**（[panel_builder.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/panel_builder.py#L359-L419) `add_spatial_features`）：在同路线、同方向、同车道、同年度 `t` 的标准 100m 单元中查找左邻 `[start-100, start)` 与右邻 `[end, end+100)`；仅当本单元与邻接单元 `structure_id` 和 `structure_category` 均非空且一致时放行（`gated_neighbor_count_t` 分布：`0` 邻 `1,193` 行、`1` 邻 `12,272` 行、`2` 邻 `40,025` 行），不满足时视为结构突变边界置 `is_structure_boundary_t = True`（`13,023` 行）；计算纵向加权均值 `{k}_gated_neighbor_mean_t` 与空间残差 `{k}_spatial_residual_t`。
   - **横向相邻车道通道现状说明（重要发现）**：经对实测表核查，广东七条高速检测台账均按**上行奇数编道（A/C/E）、下行偶数编道（B/D/F）**记录（见下表），而 `add_spatial_features` 按同 `direction_code` 查找 `ABCDEF` 顺序的 `lane ± 1`，导致整个 `asphalt_panel_v1.parquet`（`53,490` 行）中 `adjacent_lane_count_t` 全为 `0`，`6` 个横向相邻车道列（`pci_standard` / `rdi` / `rqi` 各自的 `adjacent_lane_mean_t` 与 `lateral_difference_t`）呈 `100.00%` 缺失。为保障 Pred-S1/S2/S3/S4 已封存面板与实验哈希绝对稳定，v1 面板维持该口径不回改，第 3 层各模型已通过条件缺失掩码或观测列过滤将其安全屏蔽（不产生虚假缺失噪声或分裂报错）。

| `direction_code` | `A` | `B` | `C` | `D` | `E` | `F` | 合计 |
|---|---|---|---|---|---|---|---|
| `DOWN`（下行） | `0` | `20,814` | `0` | `4,403` | `0` | `1,528` | `26,745` |
| `UP`（上行） | `20,814` | `0` | `4,403` | `0` | `1,528` | `0` | `26,745` |

   - **历史相似案例先验**（[case_priors.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/case_priors.py#L11-L191)）：
     - 分模式独立检索：`full_5` 采用 `8` 维相似度特征（`pci_standard_t, rdi_t, sri_t, distress_alligator_flag_t, structure_category, base_category, heavy_vehicle_veh_per_day, service_age_years`），`pci_fallback` 采用 `6` 维（去掉 `rdi_t, sri_t`）；
     - 固定边界分箱（不随交叉验证折叠漂移）：`pci_standard_t / rdi_t / sri_t` 宽 `5` 上限 `100`，`heavy_vehicle_veh_per_day` 宽 `1,000` 上限 `30,000`，`service_age_years` 宽 `3` 上限 `45`；若查询或参考行 `traffic_is_suspected_outlier == True`，在分箱编码时将 `heavy_vehicle_veh_per_day` 掩蔽为 `-1`（缺失）；
     - 整型 Gower 相似度每特征满分 `1,000`，**参考池强制满足四大隔离**：`after_eval_year <= t`（结果已知）、`as_of_year < t`、`route_id != focal`（跨路线）、`spatial_block_id != focal`（跨 1 km 块）；
     - 取相似度最高、次按最新结果年与 `panel_row_id` 稳定的 `top_k = 25` 条，计算相似度加权中位数 `p50` 与四分位距 `IQR` 及平均权重 `similarity_weight_t`。2020 基准年（`6,594` 行）因不存在 `after_eval_year <= 2020` 参考而冷启动为空（`has_hist_prior_t = False`），2021–2024 年（`46,896` 行）`100%` 取得有效参考先验。

### 3.4 双模式自动切换、JTG 5210—2018 校验与防泄漏审计
- **双模式自动判定**：`pci_standard_t` 为所有 `53,490` 行的必测前提；当 `pci_standard_t, rqi_t, rdi_t, pbi_t, sri_t` 五项全部非空时进入 `full_5` 模式（`40,567` 行，占 `75.84%`），任意辅助分项缺失时自动切换至 `pci_fallback` 模式（`12,923` 行，占 `24.16%`）。例如 `G0422_XINBO`（`10,780` 行）和 `S6_HEHUIGUAN`（`12,152` 行）全部为 `full_5`，而 `G2518_YUNLUO`（`9,932` 行）中 `6,112` 行为 `pci_fallback`。
- **规范 PQI 合成一致性校验**（[normative.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/normative.py)）：在 2024 年及之前检测集上核验 `0.35×PCI + 0.30×RQI + 0.15×RDI + 0.10×PBI + 0.10×SRI` 与原表实测 `PQI` 差值，7 条路段均完成校验，MAE 均在 `0.00249–0.00255` 分之间（纯属原表四舍五入至两位小数精度所致）。
- **时间切分与 23 项零泄漏审计**：
  - `train`（`as_of_year ∈ {2020, 2021, 2022}`）：`30,078` 行（`full_5` `22,715` / `pci_fallback` `7,363`，五项标签齐备 `21,719`）；
  - `val`（`as_of_year = 2023`）：`11,706` 行（`full_5` `8,926` / `pci_fallback` `2,780`，五项标签齐备 `8,926`）；
  - `test`（`as_of_year = 2024`，冻结测试集）：`11,706` 行（`full_5` `8,926` / `pci_fallback` `2,780`，五项标签齐备 `8,925`）；
  - 每个切分均通过 Arrow IPC 字节流（剥离元数据）计算 `split_content_sha256` 封存于 [panel_manifest_v1.json](file:///Users/hut/project/Road_kg/data/prediction/panel_manifest_v1.json)，`validate_panel` 的全部 **23 项**完整性与防泄漏检验结果全为 `0`。

---

## 4. 第 3 层：按模型族区分的入模特征预处理

在面板构建完成后，不同模型族按自身归纳偏置对 `asphalt_panel_v1.parquet` 执行不同的入模预处理。所有拟合统计量（均值、标准差、中位数、词典、分箱分层均值）**严格仅在各自训练折上计算**。

### 五大模型族入模预处理对比总表

| 模型族 | 特征列与双模式隔离 | 数值缺失处置 | 类别特征编码 | 尺度 / 对数变换 | 异常交通处置 | 100% 全空横向列处理 |
|---|---|---|---|---|---|---|
| **M0a 持续性** | 零特征（恒预测 $\Delta = 0$） | 不适用 | 不适用 | 无 | 不适用 | 不适用 |
| **M0b 分层漂移** | 仅 `service_age_years` + `is_main_driving_lane` | 龄期/车道缺失映射为桶 `-1`；未见桶回退全局均值 | 整数分层 `MultiIndex` | 龄期按 `[5,10,15,20]` 切分为 6 桶 | 不使用 | 不使用 |
| **M0c 岭回归** | `full_5` `46` 列 / `pci_fallback` `14` 列（Base 组） | `SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True)` | `OneHotEncoder(handle_unknown="ignore")` | `StandardScaler`（含缺失指示列） | 不使用（无 K1） | 不使用（无 K2） |
| **M1 GBDT**（CatBoost 主线 / HistGBDT / LightGBM） | `M1-Base`(`46`/`14`)；`M1+K1`(`84`/`52`)；`M1+K1+K2`(`115`/`63`)；双模式独立建模 | **CatBoost**：原生 `NaN`（`Min` 方向）；**LightGBM**：原生 `NaN`；**HistGBDT**：原生 `NaN` | `string -> fillna("<missing>")`；CatBoost 用 `cat_features`（`one_hot_max_size=32`）与 CTR | 树分裂无需单调标准化或对数变换 | 保留原值 + 传入 `traffic_is_suspected_outlier` 标志列由树自行分裂 | CatBoost/LightGBM 正常跳过；**HistGBDT** 用 `_observed_columns` 预筛剔除全空列防止分箱器报错 |
| **M2/M3 神经模型**（GRU / KG-STMTN） | `sequence` `(B,3,10)` + `base` + 可选 `k1`/`spatial`/`prior`；共享主干用 `fallback` 标记与掩码动态切头 | 输出双拼 `[标准化值, 条件缺失指示]`，非观测值填 `0.0` 并按 `applicable & ~observed` 打掩码 | 训练折建词表（`0=<UNK>`），维度 `4`；MPS 用 `one_hot @ W` 保证梯度确定 | `LOG_COLUMNS` **9 列**先做 `log1p(max(x,0))`；随后仅用训练折观测值做 Z-score（`sd<=1e-6 -> 1.0`） | 发现 `traffic_is_suspected_outlier > 0` 时，将 3 项交通流量数值强制置 `NaN` 再由掩码告知网络 | 因 `adjacent_lane_count_t == 0`，`applicable` 为 `False`，值与缺失掩码均恒为 `0.0`，不引入噪声 |

### 4.1 公共基类与严格模式隔离（[models/__init__.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/models/__init__.py)）
- 所有非神经基线与 GBDT 继承 `DualModeResidualRegressor`：
  - 目标残差化：均预测 $\Delta_{k} = y_{k,t+1} - y_{k,t}$，再通过 `current + delta` 并裁剪到 `[0, 100]` 还原指标；
  - 训练样本切分：`full_5` 模型**仅在基准年五项齐备的行**上拟合；`pci_fallback` 模型在**全部有效 PCI 跨年过渡**（包含 `full_5` 与 `pci_fallback` 样本）上拟合 `PCI_standard`；
  - `require_fit_rows` 强制拦截任何含 `split == 'test'` 或 `is_frozen_test == True` 或超过截断年份的行（Pred-S3 解封前上限为 `as_of_year <= 2022` 或含验证授权后 `<= 2023`）；
  - `feature_matrix` 仅抽取 `feature_columns(mode, groups)`：类别列先转 `string` 并用 `"<missing>"` 补空，数值列强转 `float`。

### 4.2 M0 基线与 M1 GBDT 预处理细节（[baselines.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/models/baselines.py)、[gbdt_dual_mode.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/models/gbdt_dual_mode.py)）
- **`M0b-StratifiedDrift`**：`service_age_years` 按 `[5, 10, 15, 20]` 划分为 $(-\infty, 5], (5, 10], (10, 15], (15, 20], (20, +\infty)$ 与缺失桶 `-1`，与 `is_main_driving_lane` 交叉形成分层均值漂移表；推理遇到训练集未覆盖的分层时安全回退全局 `mean_delta`。
- **`M0c-RidgeAR`**：通过 `ColumnTransformer` 对 Base 数值列串联 `SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True)` 与 `StandardScaler()`，类别列采用 `OneHotEncoder(handle_unknown="ignore", sparse_output=False)`，随后拟合 $L_2$ 正则 $\alpha = 10.0$ 的岭回归。
- **`M1-GBDT`**：主线 CatBoost 直接接收含 `NaN` 的浮点矩阵与 `"<missing>"` 字符串类别矩阵；敏感性实验的 `HistGradientBoostingRegressor` 前置拼接 `_observed_columns` 选择器自动过滤在当前折全空的特征列（如 6 个横向列及部分降级模式下全空的辅项），规避 scikit-learn 分箱器对全缺失列抛异常的问题。

### 4.3 M2 / M3 神经预处理流水线 `NeuralFeaturePreprocessor`（[kg_stmtn.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/models/kg_stmtn.py#L23-L157)）
1. **五通道张量拓扑与维度**：

| 通道张量 | 涵盖内容 | 原始列数 | 模型输入维度 | 降级模式 (`pci_fallback`) 隔离规则 |
|---|---|---|---|---|
| `sequence` | `(t-2, t-1, t)` × `5` 指标（Z-score 值 + 观测掩码） | `3 × 5` | **`(B, 3, 10)`** | 仅允许第 0 通道（`PCI`）写入，后 `4` 通道值与掩码全置 `0` |
| `base` | 基准年上下文（段长/百米标志/观测年数/趋势/滚动统计等，含 K4 下 `patch_gap` 前之外字段） | `24`（并集） | **`48`**（`24` 值 + `24` 缺失掩码） | 非 PCI 指标的趋势/滚动统计 `applicable` 位置置 `0` |
| `k1` | K1 数值工程上下文（病害/修补/结构厚度/交通/龄期弯沉/因果养护计数） | `33` | **`66`**（`33` 值 + `33` 缺失掩码） | 双模式通用 |
| `spatial` | 纵向门控邻域与横向特征（含边界/计数标志及邻域均值、残差） | `19`（并集） | **`38`**（`19` 值 + `19` 缺失掩码） | 非 PCI 列置 `0`；且依赖 `spatial_active` 门控 |
| `prior` | K2 案例先验（平均相似度权重 + `p50` + `IQR`，`hist_prior_*` 与 `hist_pci_prior_*` 规范对齐映射） | `11` | **`22`**（`11` 值 + `11` 缺失掩码） | 对齐后写入第 0 组先验槽，依赖 `prior_active` 门控 |
| `categories` | `7` 个类别特征（Base `2` 个：`lane_code, direction_code`；K1 `5` 个） | `7` | **`7` 个整型索引** | 每列独立词典映射，`0` 保留给 `<UNK>` / 缺失；嵌入维度 `4` |

2. **偏态分布对数压缩（`LOG_COLUMNS`，共 `9` 列）**：对高偏态的交通流量与破损计数字段执行 `np.log1p(np.maximum(x, 0))`，覆盖：
   - 交通量：`natural_traffic_veh_per_day`、`heavy_vehicle_veh_per_day`；
   - 破损与修补：`weighted_damage_norm_m2_t`、`patch_trace_item_count_t`、`distress_item_count_t`、`distress_alligator_structural_count_t`、`distress_long_trans_count_t`、`distress_deformation_count_t`、`distress_surface_defect_count_t`。
3. **极端交通异常掩蔽**：只要 `traffic_is_suspected_outlier > 0`（面板共 `606` 行），立即在 `k1` 通道中将 `natural_traffic_veh_per_day`、`heavy_vehicle_veh_per_day`、`heavy_vehicle_ratio_pct` 置为 `NaN`（数值清零并置条件缺失掩码为 `1`），但保留 `traffic_has_quality_flag` 与 `traffic_is_suspected_outlier` 标志位，使网络知晓“该处交通量因异常极值不可信”。
4. **条件门控与条件缺失指示符（`applicable & ~observed`）**：
   - `spatial_active = (is_structure_boundary_t == 0) & ((gated_neighbor_count_t > 0) | (adjacent_lane_count_t > 0))`；纵向邻域列仅在 `along > 0` 时设为适用，横向邻域列仅在 `adjacent > 0` 时设为适用；
   - `prior_active = (has_prior_t == 1)`，无先验（如 2020 冷启动）时所有先验特征均为 `not applicable`；
   - **关键设计**：只有当某个特征在当前样本**逻辑适用（`applicable == True`）却又确实未测（`observed == False`）**时，才将条件缺失指示位置为 `1`；若结构处于边界或邻域通道关闭，值和缺失位同时输出 `0.0`，避免门控残差与条件网络产生伪信号。
5. **仅在训练集观测值上拟合标准化参数**：`_location_scale` 仅对 `np.isfinite(values)` 求均值和总体标准差，标准差 `<= 1e-6` 时安全置 `1.0`；K3 物理正则所需的 `causal_unmaintained` 掩码严格只读取基准年 `t` 的 3 个因果养护标志（`has_same_year_t_maint`, `has_same_year_t_direction_candidate_maint`, `has_maint_conflict_le_t`），绝不读取任何 `eval_only_*` 标签，且正跳升容差 $\tau_k = \max(0.25, Q_{0.90}(\Delta_{k,\text{unmaintained}}^+))$ 仅在当前拟合折内标定。
6. **内折空间块早停重算 K2 先验**：`KGSTMTNRegressor.fit` 按 `1 km spatial_block_id` 随机切出 `15%` 内折验证块用于选轮时，对含 `k2` 特征的模型必须以 `inner_fit`（`85%` 内折训练子集）作为 `reference_pool` 重新调用 `compute_case_priors`，禁止内折验证块的已知结果渗入自身案例先验。

---

## 5. 第 4 层：Pred-S4 运营快照构建与在线情景推演预处理

### 5.1 离线运营快照与历史未评快照构建（[package_pred_s4_delivery.py](file:///Users/hut/project/Road_kg/scripts/prediction/package_pred_s4_delivery.py#L281-L400)）
1. **同源提取全量规范截面（2020–2025）**：复用与 `Pred-S0` 完全一致的 `INSPECTION_MATCHES_SQL`、`_select_annual_inspections`、`CONTEXT_SQL`、`_add_history`，导出全量实测轨迹 `segment_trajectories_2020_2025.parquet`（`68,270` 行）。
2. **先算空间邻域、再剔除已评样本**：为保证空间邻域参考截面完整，先在完整年度表上运行 `add_spatial_features`，再剔除已在 `asphalt_panel_v1.parquet` 中完成训练/验证/测试评分的行，分别生成：
   - `operational_2025_features.parquet`：**`14,744` 个单元**（`full_5` `8,925` + `pci_fallback` `5,819`，含 `42` 个规范短长单元，覆盖全部 7 条路段），供预测 `2025→2026` 使用；
   - `unscored_historical_base_features.parquet`：补齐历史基准年有实测、但缺次年检测而未进入锁定面板的单元——`2023` 年 **`36` 个**（`18` `full_5` + `18` `pci_fallback`），`2024` 年 **`0` 个**。
3. **K2 参考池与 14 项防泄漏审计**：各年未评快照以 `panel.loc[panel["after_eval_year"] <= year]` 为参考池计算 `K2` 案例先验（2025 年共审计 `368,600` 条引用，最大结果年 `2025`，违规数 `0`），并通过不含 `target_*` / `eval_only_*` 列、无未来交通、无未来养护来源等 **14 项审计（全为 `0`）**，最终随 `runtime_models_2023.pkl` / `runtime_models_2024.pkl`（MPS 确定性训练后转 CPU 序列化，与原档最大绝对差 `< 1e-5`）一同写入 [manifest.json](file:///Users/hut/project/Road_kg/results/research/performance_prediction/pred_s4_delivery/manifest.json)。

### 5.2 在线情景推演实时重算链路（[service.py](file:///Users/hut/project/Road_kg/src/pavement_knowledge/prediction/service.py#L316-L345)）
当用户在 Demo 或 `POST /api/v1/prediction/forecast` 中传入基准年 `overrides`（假设某指标变化）或 `force_mode = "pci_fallback"`（模拟辅项缺测降级）时，`PredictionService._scenario` 实时执行一致的衍生特征重建，而非仅替换单列值：
1. 更新 `{name}_t` 与对应 `mask_{short}_t`（`force_mode="pci_fallback"` 会将 `rqi_t, rdi_t, pbi_t, sri_t` 统一置空）；
2. 重算时序导数：`delta_prev_1y = current - t_minus_1`、`slope_prev_2y = (current - t_minus_2) / 2`；
3. 重算空间相对位置：`spatial_residual_t = current - gated_neighbor_mean_t`，若为 `pci_standard / rdi / rqi` 同步更新 `lateral_difference_t`；
4. 基于 `segment_trajectories_2020_2025.parquet` 中 `2020..(as_of_year - 1)` 实测值拼接新 `current`，重新计算截至 `t` 的 `rolling_min_le_t` 与 `rolling_std_le_t`；
5. 若改写了 `pci_standard`，联动更新 `patch_gap_t = pci_repaired_t - pci_standard_t`；
6. 重新判定 `input_mode`（`full_5` 或 `pci_fallback`）；
7. 若所选模型启用 `k2` 且存在 `overrides`，调用 `compute_case_priors(..., pool)`（其中 `pool` 严格限制 `after_eval_year <= as_of_year`）实时重新匹配 `25` 个跨路线历史类似工况并执行 `audit_case_prior_references`；同时在返回结果中把实测轨迹截断至 `as_of_year`（禁止把未修改情景下的后续实测拼接到假设情景中）。
8. **严格历史截面防御**：当请求 `knowledge_time_mode = "strict_as_of"` 时，由于原始检测台账缺经核实的 `available_date`（`availability_date_verified = False`），服务端直接返回 `status = "no_data"` 与原因说明，杜绝伪造严格历史回测。

---

## 6. 面板特征实测缺失率、异常与冲突处置全景表

下表列出 `asphalt_panel_v1.parquet`（`53,490` 行；`full_5` `40,567` 行；`pci_fallback` `12,923` 行）主要特征字段的真实缺失率及物理/工程来源：

| 特征组 | 典型特征字段 | 全样本缺失率 | `full_5` 缺失率 | `pci_fallback` 缺失率 | 缺失/异常成因与下游处置 |
|---|---|---|---|---|---|
| **Base 指标** | `pci_standard_t` / `patch_gap_t` | `0.00%` | `0.00%` | `0.00%` | 构建面板硬前提；`patch_gap_t` 反映修补折减程度 |
| **Base 辅项** | `rqi_t` / `rdi_t` / `pbi_t` / `sri_t` | `22.27%` / `22.26%` / `22.60%` / `23.81%` | `0.00%` | `92.16%`–`98.55%` | 降级模式下部分甚至多数辅项缺测；`pci_fallback` 模型彻底丢弃非 PCI 列 |
| **Base 滞后** | `pci_standard_t_minus_1` / `t_minus_2` | `21.95%` / `43.90%` | `21.95%` / `41.48%` | `21.96%` / `51.51%` | 序列起始年（如 2020 无前序，2021 无 `t-2`）；树模型原生分流，神经模型用序列掩码 `0` 表达 |
| **Base 辅项滞后** | `rqi_t_minus_1` / `rqi_t_minus_2` | `38.99%` / `55.71%` | `22.01%` / `41.60%` | `92.29%` / `100.00%` | 同上（首年检测及降级年份缺项叠加） |
| **K1 病害明细** | `distress_item_count_t`、`weighted_damage_norm_m2_t`、`damage_density_pct_t`、`dr_standard_pct_t` | `0.00%` | `0.00%` | `0.00%` | 全部 53,490 行均成功配对 `asphalt_PCI` 病害表；`9` 个重尾计数/面积列在神经模型做 `log1p` |
| **K1 弯沉强度** | `pssi_t`（由 `mask_pssi_t` 协同标识） | **`78.95%`** | `74.32%` | `93.49%` | 路面结构强度 PSSI 仅部分路段年度开展抽测；保留原始 `NaN` 供 GBDT/神经缺失掩码识别 |
| **K1 路面结构** | `surface_thickness_cm` / `total_thickness_cm` / 类别字段 | `0.13%` | `0.09%` | `0.28%` | 极少数无结构覆盖单元缺项；`base_thickness_cm` 缺失 `16.52%`、`cushion_thickness_cm` 缺失 `31.54%`（桥面/无垫层结构物理不存在该层） |
| **K1 结构冲突** | `has_thickness_conflict`（非缺失，值为 True） | 占比 `7.38%`（`3,948` 行） | — | — | 来自 P1 保留的 `214` 处表面层与子层之和冲突，不篡改厚度，以布尔位告知模型 |
| **K1 交通与异常** | `natural_traffic_veh_per_day` 等 4 列 | `0.62%` | `0.44%` | `1.21%` | 少量无对应年度/区间交通站观测；另有 **`606` 行**触发 `traffic_is_suspected_outlier`（神经模型强制将流量数值置 `NaN` + 掩码，K2 相似度中屏蔽重车字段） |
| **K1 龄期与设计** | `service_age_years` / `design_deflection_001mm` | `0.00%` | `0.00%` | `0.00%` | 来自 7 路 `routes` 主表全覆盖字段 |
| **K1 养护距今年** | `years_since_prior_maint_lt_t` | **`83.40%`** | `89.16%` | `65.33%` | 仅在 `< t` 有已报告车道级养护历史的行（`8,879` 行）非空；其余样本因无历史标注（≠ 未养护）留空，配合 `prior_maint_count_lt_t` 使用 |
| **K2 纵向邻域** | `pci_standard_gated_neighbor_mean_t` | `2.23%` | `1.91%` | `3.23%` | `gated_neighbor_count_t == 0`（`1,193` 行，孤立端头或双侧皆为构造物边界）时缺失；神经模型以 `spatial_active` 门控隔离 |
| **K2 横向邻域** | `*_adjacent_lane_mean_t`、`*_lateral_difference_t`（`6` 列） | **`100.00%`** | `100.00%` | `100.00%` | 上行 `A/C/E` 与下行 `B/D/F` 奇偶编道导致同向 `lane ± 1` 无命中；HistGBDT 用 `_observed_columns` 过滤，神经模型用 `adjacent > 0` 屏蔽 |
| **K2 案例先验** | `hist_prior_pci_standard_delta_p50_t` / `pbi_p50_t` | `12.33%` / `18.47%` | `14.42%` / `20.71%` | `5.77%` / `11.45%` | 主因 2020 基准年无更早跨年案例可用（冷启动 `6,594` 行 = `12.33%`）；神经模型以 `prior_active` 门控屏蔽 |

---

## 7. 方法边界与数据局限声明

1. **回顾性年度截断 ≠ 严格历史可用时间**：本数据链路通过 `as_of_year = t`、`traffic_year <= t`、`reported_year <= t AND first_evidence_year <= t` 及 `after_eval_year <= t` 严格消除了“年度后验数据渗漏”。但因原始评定工作簿普遍缺失经核实的入档签发日期（`availability_date_verified = False`），`Pred-S0`–`Pred-S3` 的对比属于**回顾性年度截面评价**；在 `Pred-S4` 在线接口请求 `strict_as_of` 模式时，系统会如实拒答而不声称具备严格当日已知性。
2. **路面结构静态属性缺有效日期**：`pavement_structures` 记录构造物区间现状与厚度冲突，原表 `effective_time_status = 'unknown'`；对于历史上是否曾通过未登记大修改变结构层厚度，系统按回顾性工程背景使用，不作历史结构绝对不变假设。
3. **交通量为断面自然车数，不代表分车道 ESAL**：所有交通特征严格保持为《路面交通流量.xlsx》中的分向收费站区间（或新阳全线汇总）自然日交通量 `veh/day`，禁止将其解读为对应百米车道的实测当量轴载次数。
4. **养护标注边界与非因果性**：评定表 D 列仅体现报表记载的历史标注，空白一律按 `unknown` 处理而非“从未养护”；模型在自然演变子集上学习到的条件期望或残差抑制不构成对任何养护工法因果疗效的推断。
5. **v1 横向邻域通道留待后续版本升级**：鉴于 `asphalt_panel_v1.parquet` 已通过 Pred-S0/S3/S4 多重哈希封存以保证论文实验完全可复现，v1 中因“上行 `A/C/E`、下行 `B/D/F` 奇偶编道”导致的横向通道全空现状保持原样冻结，并已在模型层完成安全掩蔽；若未来构建 v2 面板，可按物理车道相邻序映射（同向 `A↔C↔E` 与 `B↔D↔F`）重开横向关联通道。
