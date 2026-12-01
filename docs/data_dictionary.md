# 高速公路养护知识层：统一数据字典 (`docs/data_dictionary.md`)

> 适用版本：`0.2.0-p1p2` | 权威存储：`databases/pavement_knowledge.duckdb` 与 `data/processed/*.parquet`

---

## 1. 设计准则与全局约定

1. **单一事实来源（Single Source of Truth）**：所有清洗后的结构化工程事实与时空映射均以 `databases/pavement_knowledge.duckdb`（同源导出至 `data/processed/*.parquet`）为唯一权威来源，后续 Neo4j 图谱与 Qdrant 向量索引均须由同一 `transform_version` 构建，严禁维护冲突副本。
2. **全链路溯源**：127 份原始 Excel 的全部 **136,370 条**数据行均登记于 `source_records`，通过 `source_record_id` 与精确到工作表行/单元格的 `source_locator` 双向关联标准表主键。
3. **桩号与空间约定**：统一解析为米（`float`，`m`），规范化为升序半开区间 `[start_stake_m, end_stake_m)`，同时保留原始桩号字符串 `raw_start_stake` / `raw_end_stake` 及反向/断链异常标记。
4. **空值、零值、未知与冲突状态枚举**：
   - 空白养护历史：`maintenance_history_status = 'unknown'`（严禁视为“从未养护”）；
   - 空白全线大修年：`rehab_year_status = 'unknown'`；
   - 病害明细观测状态：`inspected_with_distress` | `inspected_only_patch_trace` | `inspected_no_distress` | `not_inspected` | `not_in_pci_detail_sheet`；
   - 病害数值状态：`measured_positive` | `measured_zero` | `anomaly_negative`；
   - 养护事件状态：`reported`（历史报表记载） | `verified`（施工合同核实，当前无） | `conflict`（跨表/跨年冲突） | `unknown`。

---

## 2. 全局枚举定义

| 枚举域 | 标准编码 | 原始值示例 | 说明 |
|---|---|---|---|
| `route_id` | `G80_GUANGYUN`, `S51_YUNLUO`, `G2518_YUNLUO`, `G0422_XINBO`, `S14_XINYANG_EAST`, `S14_XINYANG_WEST`, `S6_HEHUIGUAN` | `广云_G80`, `新阳东`, `新阳西` 等 | 路线编码（如 `S14`）不唯一，必须使用复合管养路段 ID |
| `direction_code` | `UP` / `DOWN` / `UNKNOWN` | `上行` / `下行` | 行驶方向标准码 |
| `pavement_type` | `asphalt` / `cement` / `unknown` | `沥青` / `水泥` | 路面面层类型，不同 PCI 口径禁止混算 |
| `structure_category` | `subgrade` / `bridge` / `tunnel` | `路基` / `桥梁` / `隧道` | 构造物类型 |
| `condition_grade` | `excellent` / `good` / `medium` / `inferior` / `poor` | `优` / `良` / `中` / `次` / `差` | 技术状况评定等级 |
| `spatial_granularity` | `lane_segment` / `direction_segment` / `toll_section_direction` / `full_corridor_shared_summary` | — | 显式空间统计粒度，防止方向级指标冒充百米车道实测 |

---

## 3. P1 标准事实与溯源表结构

### 3.1 `routes`（管养高速公路路段主表）
- **粒度**：独立管养高速公路路段（7 行）
- **主键**：`route_id` | **外键**：`source_record_id → source_records.source_record_id`

| 字段名 | 类型 | 可空 | 单位 | 说明 |
|---|---|---|---|---|
| `route_id` | `VARCHAR` | 否 | — | 稳定路段主键（如 `S14_XINYANG_EAST`） |
| `raw_route_name` | `VARCHAR` | 否 | — | 原表 `路段名称` |
| `route_code` | `VARCHAR` | 否 | — | 国家/省级路线编号（如 `G80`, `S14`） |
| `display_name` | `VARCHAR` | 否 | — | 标准显示名（如 `新阳东 S14`） |
| `project_name` | `VARCHAR` | 否 | — | 原表项目名称 |
| `secondary_unit` | `VARCHAR` | 否 | — | 所属二级单位 |
| `management_unit` | `VARCHAR` | 否 | — | 直接管养单位 |
| `opening_year` | `BIGINT` | 否 | `year` | 通车年份 |
| `start_stake_m` / `end_stake_m` | `DOUBLE` | 否 | `m` | 路线起讫桩号（米） |
| `route_length_km` | `DOUBLE` | 否 | `km` | 原表登记路线长度（合计 `448.382 km`） |
| `computed_length_km` | `DOUBLE` | 否 | `km` | 由起讫桩号计算的差值长度 |
| `lane_count` | `BIGINT` | 否 | `lane` | 双向主线车道数（4 或 6） |
| `design_deflection_001mm` | `DOUBLE` | 是 | `0.01mm` | 设计弯沉值（取自经过桩号核验的“路段一”子列） |
| `design_cumulative_axle_loads` | `DOUBLE` | 是 | `axle_times` | 设计年限内累计标准轴载次数（非实测年度轴载） |
| `last_major_rehab_year` | `BIGINT` | 是 | `year` | 最近一次全线大修年（原表全空，置 `NULL`） |
| `rehab_year_status` | `VARCHAR` | 否 | — | `verified` 或 `unknown` |
| `source_record_id` / `source_locator` | `VARCHAR` | 否 | — | 来源行 ID 与单元格定位符 |

### 3.2 `inspections`（历年技术状况检测主表）
- **粒度**：原始检测区间 × 评定年份 × 来源表类型（`PQI` / `asphalt_PCI` / `cement_PCI` / `MQI`）
- **主键**：`inspection_id` | **外键**：`route_id → routes.route_id`, `source_record_id → source_records.source_record_id`

| 字段名 | 类型 | 可空 | 单位 | 说明 |
|---|---|---|---|---|
| `inspection_id` | `VARCHAR` | 否 | — | 检测记录主键（`INSP_000001` 起） |
| `route_id` | `VARCHAR` | 否 | — | 所属路段 ID |
| `source_table_type` | `VARCHAR` | 否 | — | `PQI` / `MQI` / `asphalt_PCI` / `cement_PCI` |
| `spatial_granularity` | `VARCHAR` | 否 | — | `lane_segment`（含车道）或 `direction_segment`（MQI 无车道） |
| `evaluation_year` | `BIGINT` | 否 | `year` | 评定所属年度（2020–2025） |
| `inspection_date` / `date_precision` | `VARCHAR` | 是/否 | — | 原表无具体检测月日，`date_precision='year_only'` |
| `available_time_status` | `VARCHAR` | 否 | — | 资料实际可用时间状态（`unknown_retrospective`） |
| `direction_code` / `lane_code` | `VARCHAR` | 否/是 | — | 标准方向码及原始车道编码（`A`–`F` 或 `NULL`） |
| `start_stake_m` / `end_stake_m` | `DOUBLE` | 否 | `m` | 半开区间起止桩号 |
| `segment_length_m` | `DOUBLE` | 否 | `m` | 计算单元长度 |
| `pavement_type` / `pci_domain` | `VARCHAR` | 否/是 | — | 路面类型（`asphalt` / `cement`）及对应 PCI 计算域 |
| `inspected_area_m2` | `DOUBLE` | 是 | `m2` | PCI 明细表实测面积 |
| `mqi`, `sci`, `bci`, `tci` | `DOUBLE` | 是 | `index_0_100` | MQI 综合及路基/桥隧/沿线设施分项（仅 MQI 表） |
| `pqi`, `rqi`, `rdi`, `pbi`, `pwi`, `sri`, `pssi` | `DOUBLE` | 是 | `index_0_100` | 路面综合及行驶质量/车辙/跳车/磨耗/抗滑/结构强度分项 |
| `pci_standard` / `dr_standard_pct` | `DOUBLE` | 是 | `index_0_100` / `%` | 规范口径 PCI 与破损率 DR |
| `pci_repaired` / `dr_repaired_pct` | `DOUBLE` | 是 | `index_0_100` / `%` | 修补折减口径 PCI（`PCI（修补）` / `修补后PCI`）与破损率 |
| `mqi_grade`, `pqi_grade`, `pci_standard_grade`, `pci_repaired_grade` | `VARCHAR` | 是 | `grade` | 标准化评定等级（含 MQI 合并列 P 解析等级） |
| `distress_observation_status` | `VARCHAR` | 否 | — | 区分实测有病害、仅修补痕迹、实测无病害与非病害明细表 |
| `maintenance_history_raw` / `maintenance_history_status` | `VARCHAR` | 是/否 | — | 原表 D 列原文及状态（`reported` / `unknown`） |
| `paired_pqi_inspection_id` | `VARCHAR` | 是 | — | 同单元同年度 PQI 表与 PCI 表互链 ID |
| `has_quality_flag` / `quality_flags` | `BOOLEAN` / `VARCHAR` | 否 | — | 异常/回填/方向冲突等质量标记 |

### 3.3 `distress_records`（病害与修补痕迹明细长表）
- **粒度**：PCI 检测记录 × 非空病害（或修补痕迹）项 × 严重程度
- **主键**：`distress_record_id` | **外键**：`inspection_id → inspections.inspection_id`

| 字段名 | 类型 | 可空 | 单位 | 说明 |
|---|---|---|---|---|
| `distress_record_id` | `VARCHAR` | 否 | — | 病害明细主键 |
| `inspection_id` / `route_id` | `VARCHAR` | 否 | — | 关联 PCI 检测记录与路段 |
| `pavement_domain` | `VARCHAR` | 否 | — | `asphalt` 或 `cement`（两套独立病害编码体系） |
| `distress_category` / `distress_code` / `distress_name_cn` | `VARCHAR` | 否 | — | 病害类别、标准编码与中文名 |
| `severity` | `VARCHAR` | 否 | — | `light` / `medium` / `heavy` / `none` |
| `is_patch_trace` | `BOOLEAN` | 否 | — | `True` 表示条状/块状修补痕迹检测量，非有日期养护事件 |
| `measured_value` / `value_state` / `unit` | `DOUBLE` / `VARCHAR` | 否 | `m2` 或 `m` | 实测值、数值状态（`measured_positive` / `measured_zero`）与原始单位 |
| `norm_weight` / `repaired_weight` | `DOUBLE` | 是 | `ratio` | 原表表头提取的规范 PCI 与修补后 PCI 换算权重 |
| `weighted_damage_norm_m2` / `weighted_damage_repaired_m2` | `DOUBLE` | 是 | `m2` | 换算破损面积 `measured_value × weight` |

### 3.4 `pavement_structures` 与 `structure_layers`（路面结构区间及逐层材料表）
- **`pavement_structures`**：主键 `structure_id`；记录方向级构造物区间（`subgrade` / `bridge` / `tunnel`）、路面与基层类型、原表面层/基层/垫层/总厚度（`cm`）、逐层解析合计厚度、厚度矛盾标记 `has_thickness_conflict`（如河惠莞 214 座桥梁 `9 cm` vs `4.5+5.5=10 cm`）、有效时间状态 `effective_time_status='unknown'` 以及未定义语义的原表 `raw_remark`。
- **`structure_layers`**：主键 `layer_id`，外键 `structure_id`；按自上而下 `layer_order` 记录 `upper_surface` 至 `cushion` 各层（含逗号拆分后的倒装复合底基层子层）的 `parsed_thickness_cm`、`material_code`、`standard_material_name`、`gradation`、`is_modified_binder` 与改性剂/水泥剂量详情。

### 3.5 `traffic_records`（历年断面自然交通量表）
- **主键**：`traffic_record_id`；权威来源仅限 6 份《路面交通流量.xlsx》（严禁混入评定表内嵌快照列）。
- **核心字段**：`route_id`、`traffic_year`、`direction_code`、`toll_section_name`、`spatial_granularity`（区分 `toll_section_direction` 与新阳东/西 2017–2023 年 `full_corridor_shared_summary`）、`start_stake_m`、`end_stake_m`、`natural_traffic_veh_per_day`（单位明确为 `veh/day_natural_not_esal`，不折算车道流量或当量轴载）、`heavy_vehicle_veh_per_day`、`heavy_vehicle_ratio_pct`、`vehicle_type_1_count`～`vehicle_type_6_count`、`vehicle_type_other_count`、`quality_flags`（含云罗 G2518 2022 年双向异常高值标记）。

### 3.6 养护历史与工法词典系列表
- **`treatment_dictionary`**（PK `treatment_id`）：工法标准名、父工法 ID、初步技术分类、施工工艺类型、材料族、粒径 `nominal_max_aggregate_mm`、变体（如 `HET-Y(A)-STEEL-SLAG`）及审核状态 `review_status`（其中 `4cmGAC-16` 保持 `pending_review`）。
- **`maintenance_observations`**（PK `observation_id`）：按 `(route_id, spatial_granularity, direction_code, lane_code, start_stake_m, end_stake_m, reported_year, raw_measure_name)` 跨年跨表去重后的单元级养护标注，记录 `first_seen_eval_year`、`earliest_non_backfill_eval_year` 与 `has_backfill_occurrence`。
- **`maintenance_observation_sources`**（PK `obs_source_id`）：保留 `observation_id ↔ source_record_id` 多对多证据及单次标注是否跨期回填 `is_backfilled_into_earlier_table`。
- **`maintenance_events`**（PK `event_id`）与 **`maintenance_event_observations`**（PK `event_obs_id`）：仅对同路段、同粒度、同方向、同车道、同标注年、同措施的**空间相邻或重叠**单元归并生成候选事件（不把全线不相邻区间强行合成单一合同工程），区分 `event_status = 'reported'` 与 `'conflict'`（如新博 2024/2025 UHPP、新阳东 2022/2023 Novachip）。

### 3.7 `source_records` 与 `data_conflicts`
- **`source_records`**（PK `source_record_id`，136,370 行）：保存每条原始 Excel 数据行的文件 SHA-256、工作表、行号、`source_locator`、映射目标表与主键、`processing_status` 及紧凑 `raw_values_json`。
- **`data_conflicts`**（PK `conflict_id`）：集中登记结构厚度矛盾、河惠莞 MQI 方向标签冲突、超范围负分值、极端交通量及养护年份冲突。

---

## 4. P2 多源时空关联表结构

### 4.1 `segment_master`（百米车道单元主表）
- **主键**：`segment_id`（格式 `{route_id}_{direction_code}_{lane_code}_{start_int}_{end_int}`，如 `S51_YUNLUO_UP_A_50900_51000`）
- **核心标志位**：
  - `is_canonical_non_overlapping_grid`：标准不重叠百米参考网格标志（隔离广云 G80 2021–2023 年 `53200–53317` / `53317–53400` 替代分段，保证全线覆盖率分母严丝合缝为 100%）；
  - `is_common_ab_comparable_set`：各路段历年 PQI 共同覆盖的 A/B 车道可比样本标志（共 8,962 个单元）。

### 4.2 空间映射四表
1. **`segment_inspection_mapping`**（PK `seg_insp_map_id`）：关联 `segment_master ↔ inspections`，记录 `overlap_length_m`、`coverage_ratio`、`lane_compatibility`、`match_method`（`exact_lane_interval` / `cross_year_shifted_lane_overlap` / `direction_level_mqi_candidate` / `direction_conflict_ambiguous_candidate`）与 `confidence_status`。
2. **`segment_structure_mapping`**（PK `seg_struct_map_id`）：关联 `segment_master ↔ pavement_structures`，记录构造物类别、覆盖比例及厚度冲突传递状态。
3. **`segment_traffic_mapping`**（PK `seg_traffic_map_id`）：关联 `segment_master ↔ traffic_records`，按年度与方向关联收费站断面或全段汇总交通量，保留源统计粒度与异常流标记。
4. **`segment_maintenance_mapping`**（PK `seg_maint_map_id`）：关联 `segment_master ↔ maintenance_events`，严格区分车道级标注（`reported_lane_annotation`）与 MQI 未知车道方向级候选关联（`candidate_unknown_lane`）及年份冲突（`conflict`）。

### 4.3 时序关联双表
1. **`inspection_temporal_links`**（PK `insp_temp_link_id`）：按 `PQI_lane`、`PCI_lane`、`MQI_direction` 通道构建同一空间单元历年检测前后序链 `curr_inspection_id → next_inspection_id`，记录 `year_gap`、`is_consecutive_year`、`has_missing_intervening_years` 与 `pavement_type_changed`。
2. **`event_inspection_temporal_links`**（PK `evt_insp_link_id`）：构建 `(segment_id, event_id)` 与历年检测的前后关系：
   - 同年检测一律标为 `same_year_order_status = 'same_year_order_unknown'`；
   - 识别最近明确前测（`before_eval_year < reported_year`）与首个明确后测（`after_eval_year > reported_year`）；
   - 检查是否存在同年多措施、前后测窗口内其他养护介入或年份冲突，给出布尔字段 `can_compute_observational_delta` 供 P6 案例库安全调用。

## P6 历史工程案例库（0.6.1-p6）

| 表或字段 | 粒度和用法 |
|---|---|
| `maintenance_cases` | 一行对应一个候选事件区间，或该事件的一个已知车道空间单元。父 ID 由事件 ID 构成，子 ID 再包含单元 ID。通过 `parent_case_id` 回查。 |
| `case_segment_mapping` | 一行对应案例与单元的一次空间映射，含原始事件 ID、交集长度（米）、目标单元覆盖率及可信状态。方向级候选仅生成父案例。 |
| `case_group_id` / `spatial_eval_block_id` | 前者归并同路段方向、同年同工法的连续或重叠标注，后者跨年归并同路段方向的连续或重叠区间。评价划分按组进行，跨年防泄漏优先使用空间块。分组 ID 随数据构建版本引用。 |
| `before_*` / `after_*` | 明确前后测口径；PQI 与 PCI 分别保存检测 ID。合并年份指最近前测或首个后测年。各指标精确观测年份通过对应 ID 回查。`temporal_candidates_json` 保存 P2 候选指针，同年未知和冲突候选需结合状态解读。 |
| `observed_*_delta` | 无冲突且前后期间无干扰的子单元按同名指标计算后测减前测。父区间仅在各子单元均满足等级条件时汇总有效配对差。混合等级区间通过子案例回查。 |
| `subsequent_trajectory_json` | 子案例按年保存后续实测状态。遇后续已报告的车道养护时，截断在其标注年之前。父案例通过子 ID 回查各条轨迹。 |
| `strict_features_json` | DuckDB/Parquet 中严格历史特征，对应 JSONL 的 `decision_time_retrieval_features`。须有可用时间证据。缺失时为空对象，严格摘要 `pre_decision_query_text` 为空。 |
| `retrospective_pre_state_features` / `retrospective_pre_state_text` | 供回顾性相似工况使用的前态特征及文本。交通保留断面粒度，结构资料有效时间待核实。扁平表的 `pre_*` 也属于此口径。 |
| `historical_action_and_post_observations` / `full_case_audit_summary` | 供查询结果和审核使用，包含实际标注工法、后测、观测差值与截断状态。禁止进入养护前的特征索引。 |
| `case_quality_grade` | A/B 可进入回顾性工况比较，C 仅供历史应用查询，D 供冲突审计。等级与严格历史可用性单独判断。 |
| `primary_source_locator` / `source_record_ids_json` | 保留主要 Excel 单元格位置和关联来源行。图中可从案例到候选事件再经养护标注回查所有证据。 |

当前版案例键替代草稿中的顺序号。旧样例可按事件 ID 及单元 ID 定位对应记录。复跑入口为 `uv run --frozen python scripts/build/build_cases.py`，同步重建本地图谱导入包。
