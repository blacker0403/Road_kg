# P0—P9 详细开发工作清单

> 配合根目录 `AGENTS.md` 与 `docs/research_plan.md` 使用。本文件规定实施任务、产物和验收标准。所有勾选必须基于真实运行结果；待补资料、未执行测试或未审核知识不得标为完成。路径为相对于项目根目录的建议路径。

## P0 原始数据审计（优先执行）

**输入**：原始 Excel、费用参考 DOCX、汇总 MD；如已提供规范，登记但不在本阶段抽取规则。

- [x] 检查已有仓库、Python 环境与 `uv`，创建最小可运行工程和配置。
- [x] 递归扫描五个资料目录及其文件；排除临时文件，记录文件大小、哈希、路径、读取状态。
- [x] 识别道路、路线编号、管养区段、年度、工作表及表类型：PQI、MQI、沥青 PCI、水泥 PCI、路段信息、结构信息、交通量、费用参考。
- [x] 识别多行/合并表头、数据起始行、公式及缓存值、空行、合计行；不盲目套用固定行号。
- [x] 统计各表行数、字段、类型、单位、检测年份和车道覆盖、缺失/零值/异常/重复；区分源表行数与去重后的记录数。
- [x] 建立字段映射候选，保留未识别字段；建立来源定位（文件、sheet、行、列或 DOCX 表格位置）。
- [x] 对照汇总 MD 的127份 Excel、136,370条原表行、52组历史养护标注进行核对；如不一致，说明实际口径差异而非强行凑数。
- [x] 登记所有已知数据质量问题（见文末专项清单），识别新问题。

**产物**：`results/audit/source_manifest.csv`、`raw_schema.json`、`data_audit.md`、`data_issues.csv`；`configs/field_mapping.yaml`；初始化 README、环境配置及必要测试。

**验收**：所有扫描文件都有明确状态；读取失败、格式异常及未识别字段均有记录；可按路径定位抽样记录；原始文件哈希不变。运行审计并保存报告；无原始文件则不得声称完成实际数据审计。

## P1 数据清洗与标准化

**输入**：P0 审计结果及原始资料。使用明确字段映射和统一数据字典；对无法确认的值保留原文及质量标记。

### P1.1 道路基础属性
- [x] 分别定义广云 G80、云罗 S51/G2518、新博 G0422、新阳东/西 S14、河惠莞 S6 的稳定 route_id；路线编号不能单独作为唯一键。
- [x] 解析桩号为米（K52+373 → 52373），保留原值、可能的断链或桩号异常；上下行区间统一数值边界，保留行驶方向。
- [x] 标准化通车年份、车道数量、方向、车道原始编码、管理单位、设计弯沉（0.01 mm）、累计设计轴载；车道含义不明时不得猜测。

### P1.2 检测与病害
- [x] 提取 PQI、PCI、PCI（修补）、RQI、RDI、PBI、PWI、SRI、PSSI、等级，以及 MQI、SCI、BCI、TCI 等实际存在字段；区分指标口径、来源与单位。
- [x] 区分沥青/水泥 PCI；保留破损率、病害权重、规范 PCI、修补后 PCI 等原表字段；重算结果若有需要另存并注明标准版本。
- [x] 病害明细长表化：检测记录 ID、病害标准名、严重度、检测量、单位、检测面积、权重、原值及来源。龟裂、块裂、纵裂、横裂、坑槽、松散、沉陷、车辙、拥包、泛油及修补等以真实列定义为准；水泥病害采用独立字典。
- [x] 区分长度、面积、数量、加权破损面积；不把修补痕迹当成有施工日期的养护事件。
- [x] 检测异常范围、重复行、不同表同单元异值；保存冲突记录，不用平均值掩盖差异。

### P1.3 结构与交通
- [x] 提取结构区间、构造物（路基、桥梁、隧道）、面层/基层/垫层、逐层材料及厚度；厚度合计矛盾标记。
- [x] 建立材料术语映射，保留原始材料与改性信息；结构有效时间未知时标记未知。
- [x] 提取收费站间交通断面、方向、年份、自然交通量、重车数量/比例、1—6型车及其他；保留原始统计粒度、单位和范围。
- [x] 不臆造车道级交通量、不将自然交通量或设计累计轴载直接视为实测年度等效轴载。

### P1.4 养护历史
- [x] 从年度评定表 D 列及核实后的其他来源提取养护原文；拆分多个年份/措施，解析年份、工法、厚度、材料及变体；无法识别原文进入待审核字典。
- [x] 建立别名映射：普通微表、超级微表、精表处、超粘磨耗层、高韧超薄、Novachip、HET-P、HET-Y（A/B/C及钢渣变体）、UHPP、OGFC-10、就地热再生、激光纹理雕刻、铣刨重铺/调平、DCG注浆等；保留 GAC 粒径与厚度，4cmGAC-16 等不明确工法不得擅自认定为铣刨。
- [x] 跨年度、跨表复记的养护标注去重但保留 observation → source 的多对多证据；同年同措施不同区间不得全部合成一个工程。
- [x] 生成候选 maintenance_event，区分 reported、verified、conflict、unknown；实际开工/完工、合同号若无资料则为空。
- [x] 空白养护历史标记未知；不认定为未养护。区分标注年份、表所属年度、实际资料可用时间和施工日期。

### P1.5 标准数据输出

| 表 | 粒度与主要字段 |
|---|---|
| routes | 管养路段；route_id、路线号、区间、通车年 |
| inspections | 原始检测区间×检测时间×来源/口径；inspection_id、方向、车道、指标 |
| distress_records | 检测记录×病害类型×严重度；值、单位、权重 |
| pavement_structures / structure_layers | 结构区间及逐层材料、厚度、有效时间 |
| traffic_records | 断面×方向×年份；自然交通量、车型及重车 |
| maintenance_observations | 原始养护标注；原文、时间、范围、来源 |
| maintenance_events | 候选/已核实事件；措施、区间、时间精度、状态 |
| treatment_dictionary | 工法标准名、变体、别名、审核状态 |
| source_records | 来源定位、哈希、原始值、转换版本 |

- [x] 输出 Parquet 与 DuckDB；为表定义主键、外键、类型、可空性、单位、枚举及粒度。
- [x] 输出 `docs/data_dictionary.md`、`results/preprocessing/cleaning_report.md`、异常/重复/缺失/冲突明细、原始行到标准 ID 映射、配置版本。

**验收**：每表主键唯一，关系可追溯，所有源行有处理状态；抽样核对真实单元格与标准值；缺失与零值、PCI 口径、养护证据状态不混用。测试桩号、文本拆分、厚度解析、单位、去重及异常逻辑。

## P2 多源数据时空关联

**输入**：P1 数据、字段和来源字典。

- [x] 建立百米车道单元主表 `segment_master`；稳定 ID 由 route_id、方向、车道、起止桩号构成，如 `S51_YUNLUO_UP_A_50900_51000`。允许端部不足100m或原表不同分段，保留原始区间及映射。
- [x] 保留 MQI 区间、结构、交通断面、施工标注的原始粒度。以道路、方向、车道兼容性和区间交集进行关联，不跨路线强行匹配。
- [x] 实现区间交集长度 `max(0,min(end_i,end_j)-max(start_i,start_j))`，覆盖比例为交集长度/目标单元长度；使用半开区间，避免仅接触端点产生重叠；检查零长度/反向桩号。
- [x] 对 PQI/PCI、结构、交通、养护分别输出一对多/多对多映射、交集长度、比例、匹配方式和可信状态；未知车道只能作为方向级候选关联。
- [x] 需要汇总时根据指标定义决定是否可长度加权，防止重复覆盖超过100%；不可把病害数量无依据按长度拆分。
- [x] 构建同一单元历年检测顺序，区分同年多次或不同口径记录；保留不连续年份；共同 A/B 车道可用于可比年度统计，但不删除其他真实车道资料。
- [x] 建立候选事件前后检测关系：有日期按时间判断，仅有年份则同年顺序未知；冲突、重复施工、其他养护介入均标记，不强行关联。
- [x] 建立 as-of 检索：分别控制事实发生时间与资料可用时间，未知可用时间的历史资料仅用于回顾性视图，不能作为严格历史回测已知信息；规范版本同理。
- [x] 输出匹配统计、未匹配区间、跨年车道覆盖变化与抽样核查报告。

**产物**：`data/processed/segment_master.parquet`、`segment_inspection_mapping.parquet`、`segment_structure_mapping.parquet`、`segment_traffic_mapping.parquet`、`segment_maintenance_mapping.parquet`、时间映射表；`results/alignment/spatial_matching_report.md`、`temporal_matching_report.md`。

**验收**：抽样手算区间重叠及时间顺序一致；跨路线、端点接触、部分覆盖、多区间、未知车道、同年未知顺序和未来信息都有测试；未匹配记录可查询；输出覆盖率及分母定义。

## P3 领域本体与图谱 Schema

**输入**：实际字段、空间/时间映射、已有规范或工法资料。先设计满足查询需求的最小本体，再迭代扩展。

- [x] 自顶向下定义规范、病害、工法、性能、适用条件；自底向上映射实际道路实例；记录未覆盖术语。
- [x] 设计三个关联子图：领域概念知识、道路时序实例、历史工程案例。区分概念、观测、规则、推断与证据。
- [x] 建立实体 Label、唯一 ID、必需/可选属性、单位、枚举、关系方向、允许的头尾类型及基数。
- [x] 数值优先作为属性或结构化表字段；病害明细可保存在 DuckDB 并通过 ID 关联，不要求将每个数值变成节点。
- [x] 支持规范版本、适用范围、来源、有效时间、资料可用时间、审核状态、置信/质量依据与术语消歧；不要无来源推断因果边。

**建议实体**（不是固定数量）：`Route, Lane, Segment, Structure, Material, Inspection, PerformanceIndicator, DistressType, ConditionGrade, TrafficSection, TrafficRecord, MaintenanceEvent, Treatment, TreatmentCategory, ApplicabilityRule, MaintenanceCase, CostReference, ServiceLifeReference, Standard, Clause, Source`；必要时加入 DistressObservation、MaintenanceObservation、StructureLayer。

| 头实体 | 关系 | 尾实体 |
|---|---|---|
| Route | HAS_SEGMENT | Segment |
| Segment | BELONGS_TO_LANE / ADJACENT_TO | Lane / Segment |
| Segment | HAS_STRUCTURE / HAS_INSPECTION | Structure / Inspection |
| Structure | CONTAINS_MATERIAL | Material |
| Inspection | NEXT_INSPECTION | Inspection |
| Inspection | HAS_DISTRESS / EVALUATED_AS | DistressType / ConditionGrade |
| Segment | COVERED_BY | TrafficSection |
| TrafficSection | HAS_TRAFFIC_RECORD | TrafficRecord |
| Segment | AFFECTED_BY | MaintenanceEvent（含覆盖比例与核实状态） |
| MaintenanceEvent | USES_TREATMENT | Treatment |
| MaintenanceEvent | BEFORE_INSPECTION / AFTER_INSPECTION | Inspection（时间明确时） |
| Treatment | BELONGS_TO_CATEGORY / HAS_RULE | TreatmentCategory / ApplicabilityRule |
| Treatment | APPLICABLE_TO | DistressType（仅有证据的概括性关联） |
| Treatment | HAS_COST_REFERENCE / HAS_LIFE_REFERENCE | CostReference / ServiceLifeReference |
| Standard | CONTAINS_CLAUSE | Clause |
| ApplicabilityRule | SUPPORTED_BY | Clause / Source |
| MaintenanceCase | BASED_ON_EVENT | MaintenanceEvent |
| 工程事实、知识、规则 | DERIVED_FROM | Source |

- [x] 对复杂适用性使用规则节点，不以简单 APPLICABLE_TO 边替代条件组合。
- [x] 建立 YAML/JSON Schema 校验器、示例节点与边、非法类型测试；版本化本体及术语表。

**产物**：`ontology/entities.yaml`、`relationships.yaml`、`properties.yaml`、`concept_dictionary.yaml`、`treatment_taxonomy.yaml`、`ontology.json`；`docs/ontology_design.md`，本体校验脚本与测试。

**验收**：至少用一个真实来源的道路/养护标注完成端到端实例化测试；Schema 可扩展、关系类型约束有效；原始事实与推断可区分。

## P4 规范、病害、工法、费用和规则知识库

**输入**：真实规范、指南、项目工法、费用 DOCX、术语字典。未提供的规范列出资料需求，不编造或自行填充条款。

### P4.1 规范文档
- [x] 登记标准编号、名称、发布/实施时间、版本、适用范围、有效状态、来源及文件哈希；未经核实不认定现行有效。
- [x] 提取章节、条款、表格、公式、页码与父子层级；保留原文与可定位 ID，表格保留表头和脚注，必要时人工核查扫描件。
- [x] 以条款/表格/上下文为边界切分，支持父条款和邻近上下文检索；对版本替代关系与冲突建立记录。
- [x] 优先覆盖技术状况评定、沥青路面养护、预防养护、养护设计及广东地方指南；核实来源后导入。

### P4.2 病害与工法
- [x] 病害字段：标准名、别名、路面类型、分类、严重度定义、典型特征、潜在成因、影响指标、检测方法、条件化适用工法、来源。潜在原因不是对具体路段的确诊。
- [x] 工法字段：ID、名称、别名、父类/变体、目的、适用病害/结构/交通/路面、限制条件、厚度、材料、施工要求、费用/寿命引用及来源。
- [x] 工法初步分类：表面处治、薄层磨耗、超薄罩面、再生、功能恢复、面层修复、结构补强；正式预防/修复养护类别依规范与施工目的核实，不仅凭名称判定。
- [x] 先覆盖原始历史出现的工法，再扩展费用参考表中其他工法；未确认的名称与别名进入审核队列。

### P4.3 参考费用和寿命
- [x] 抽取《养护措施费用.docx》附录 A.1-1～A.1-5、A.2 系列表格；按工艺、厚度、材料、路面类型保存独立参考记录。
- [x] 保存单价上下界、原始单位、厚度、价格时点（未知则空）、一般寿命区间或开放上限、原文表号及审核状态。示例：超级微表 1cm/35元每平方米/4–5年；HET-P 2–3cm/70–75元每平方米/6年以上（资料参考）。
- [x] UTAC 原表“55元/m1”单位待核，不自动改为 m²；A.1-5 标题“中、轻交通”与表内“重、特重”冲突，暂不启用相应规则。
- [x] 不把实际工程量、结算价、寿命编入数据库；这些资料目前未提供。若后续补充，独立记录。

### P4.4 可执行规则
- [x] 定义条件 AST/DSL：比较运算（=、范围、>, >=、<、<=、in）、AND/OR/NOT、必要/推荐/排除条件、缺失策略、版本/适用范围、来源原文、审核状态。
- [x] 抽取规范与工法适用性矩阵中的条件组合，生成待复核规则，不自动启用 LLM 抽取结果。
- [x] 规则审核流程：draft → pending_review → approved/active 或 rejected；仅经核实且适用的规则可参与正式推理；冲突保留，非适用来源不强制套用。
- [x] 对规则字段、单位、阈值边界、条件组合和证据进行校验；规则例子使用 synthetic 标识，不能当正式知识。

**产物**：`data/processed/standards.jsonl`、`clauses.jsonl`、`distress_knowledge.jsonl`、`treatment_knowledge.jsonl`、`cost_references.parquet`、`life_references.parquet`；`ontology/rules/`；`results/knowledge/knowledge_extraction_report.md`、`pending_review.jsonl`、规则冲突表。

**验收**：每条启用规则有原文及审核依据；按原文抽样核对；价格/寿命保留参考属性；缺失资料和冲突规则清晰可见；无已核实条款时该部分只报告待补充，不宣称完成规范推理。

## P5 时序养护知识图谱

**输入**：P1—P4 标准事实、映射、本体及领域知识。

- [x] 使用 Neo4j 导入实体及关系，建立唯一约束、索引、批量写入及幂等 MERGE；保存映射证据及构建版本。P7 接续时完成本机 Bolt 两次导入及在线回读，详见 [P7 验收报告](../results/retrieval/retrieval_report.md)。
- [x] 关联道路单元、结构、交通、历年检测和养护事件；对时间顺序确定的检测建立 NEXT_INSPECTION；对冲突事件保存标注证据，不伪造施工时间。
- [x] 关联工法、适用规则、规范条款、费用/寿命参考、数据来源。P6 后补充案例节点并验证。
- [x] 节点和边均可追溯到 DuckDB 或文档证据；对数字字段保留统一事实来源，图谱中的冗余属性由同一版本刷新。
- [x] 编写查询模板及测试：Q01 道路/车道/单元；Q02 历年指标；Q03 病害；Q04 结构材料；Q05 交通；Q06 养护史；Q07 工法应用位置；Q08 事件前后检测（明确/未知）；Q09 适用条件；Q10 参考费用寿命；Q11 规则原文；Q12 来源；Q13 as-of；Q14 冲突记录。
- [x] 检查重复实体/边、悬空引用、Schema、单位、区间、时间、来源完整性、图谱与结构化数据一致性；输出节点/边分类统计、度分布及抽样准确性。

**真实实例测试候选**：云罗 S51 上行 A、C，K36+400—K36+800 区间有2020年1.2cm高韧超薄磨耗层标注（汇总文件第133—136行）；以原始文件核验具体检测和施工顺序，不填假设指标。

**产物**：`scripts/build/build_graph.py`、图谱导入文件、Cypher 模板、节点及关系统计、`results/graph/graph_quality_report.md`、图谱子图导出。

**验收**：重复构建节点/边数量不无故增加；Q01—Q14 按现有资料测试，缺失/未审核知识正确返回状态；源记录到图谱与反向追溯均可运行；Neo4j 不可用时不得将未运行的导入标为完成。

## P6 历史工程案例库

**输入**：候选/已核实事件、时空映射、检测状态、结构与交通、工法知识。

- [x] 建立工程区间级父案例（相同工法、时间、方向及兼容车道的连续/重叠标注范围）和百米单元级子案例；父案例若仅根据标注归并，明确 `candidate_group`，不声称实际合同工程。
- [x] 保存案例 ID、事件 ID、父工程/候选组 ID、道路背景、原始施工覆盖范围、观测前后状态、病害、交通、结构、厚度、材料、时间精度、来源及冲突信息。
- [x] 使用 P2 时间关系关联最近明确前测和首个明确后测；同年顺序不明则保留候选、不计算伪前后差；2019及更早措施可能只有后测，2025措施可能无明确后测。
- [x] 保存后续检测轨迹，记录再次养护及观测截断；直接计算实际观测变化（如 after PCI − before PCI），不把变化解释为因果效应，不进行预测。
- [x] 构建检索特征时仅使用查询决策时可知的背景及养护前状态；将实际措施与养护后观测分开存储，防止答案泄漏。
- [x] 生成结构化 JSONL、Parquet 及可检索摘要，摘要忠实于事实，缺失项明示；不允许生成模型补全历史数据。
- [x] 质量分级：A（时间核实且前后检测完整）；B（时间基本明确、部分检测/工况缺失）；C（仅历史标注，顺序不明确）；D（明显冲突）。正式检索按任务过滤，D 不作可靠案例推荐；C 只用于应用历史等允许的查询。
- [x] 统计各工法、道路、年份、完整度与独立工程/候选组规模；为后续评价提供分组 ID，避免相邻单元重复。

**产物**：`maintenance_cases.parquet`、`maintenance_cases.jsonl`、`case_segment_mapping.parquet`、`case_summaries.jsonl`、`results/cases/case_quality_report.md`。回填 P5 案例关联。

**验收**：随机抽查父子案例和原始证据；所有前后关系有明确时间状态；观测变化计算正确；52组不是预设案例数；缺前测/后测或冲突案例不输出虚假变化。

## P7 多源知识融合检索与规则推理（核心算法）

**输入**：P5/P6 图谱、案例，P4 规范与规则；算法细节见 `docs/research_plan.md`。本期仅输出证据、相似案例和知识约束下的候选工法，不作预测或最优决策。

### P7.1 四通道联合检索
- [x] 查询解析：识别路线、管养区段、方向、车道、桩号、年份、指标、病害、工法；术语同义映射及歧义识别。
- [x] 结构化通道：DuckDB 参数化 SQL，支持历年状态、病害、交通、结构、费用等准确事实及指定时间截面。
- [x] 图谱通道：Neo4j 参数化 Cypher，实体链接、预定义关系路径、一至三跳可配置检索、节点/边和来源返回；限制扩展规模，避免全图遍历。
- [x] 文本通道：使用相同条款语料构建 BM25 和 Qdrant dense 向量索引；按规范版本、适用范围、路面及 as-of 时间过滤，RRF 融合，按需 rerank；记录模型版本、切分配置、索引版本。
- [x] 案例通道：根据待查询路段养护前工程状态检索多维相似案例，支持父/子层级、质量过滤及来源关联。
- [x] 建立查询路由和多通道融合：保留数值事实、原文与图谱路径；不同类型证据不盲目比较原始分值，对同类排名可用 RRF；结果去重并保留原始证据 ID。

### P7.2 工程案例相似度
- [x] 技术状况（PCI/RQI/RDI/SRI）、病害（类型/严重度/检测量）、结构（路面/基层/材料）、交通（交通量、重车）、服役及养护历史、语义描述六个维度，初始权重 0.30/0.30/0.15/0.10/0.10/0.05，全部可配置。
- [x] 连续数值：训练/开发集范围或工程定义范围归一化距离；类别：精确匹配或经核实的本体层级；病害集合：加权 Jaccard，数量与严重程度使用单位一致的数值/有序相似度；语义：余弦相似度，经统一映射到 [0,1]。
- [x] 计算有效维度加权平均与信息覆盖率；区分双方确实无病害和未检测；无有效可比维度返回不可比较。
- [x] 对覆盖不足的案例采用可配置的最小覆盖阈值或覆盖惩罚；输出每维分数、缺失信息、覆盖率和过滤原因。
- [x] 依据明确的工程边界过滤不兼容的路面或构造物，过滤策略应配置化且可解释；历史案例相似不意味着工法自动适用。
- [x] 支持同工程去重/父组多样化、跨道路检索、案例等级过滤；不能将查询案例自身、同组相邻百米子案例或未来信息作为评估证据。
- [x] 检索输入仅使用养护前可知特征，案例措施及后测结果作为检索返回内容，不进入模拟历史方案查询的相似度特征。

### P7.3 图谱增强与规则引擎
- [x] 将实体—指标—条款、病害—工法—规则、道路—结构/交通—限制、历史事件—案例—来源等路径转换为可追溯上下文。
- [x] 实现确定性规则解释器，不执行任意字符串代码；支持单位检查、条件组合、必要条件/排除条件、优先级/版本及适用范围。
- [x] 输出适用 `applicable`、不适用 `not_applicable`、信息不足 `insufficient_information`、冲突 `conflict`；无可用已审核规则时返回信息不足。排除条件有确切证据时不得被文本生成覆盖；规则冲突按事先明确的有效性与优先级处理，无法解决则返回冲突。
- [x] 返回逐条件命中情况、输入值、缺失字段、规则 ID、来源条款、未解决冲突；明确适用只表示已核实规则范围内条件成立，不是最终推荐。
- [ ] （本阶段未启用，可选项。）可选接入同一基础 LLM 进行证据约束问答，固定结构化输出、提示词和引用 ID；不允许 LLM 编造事实或绕过规则。核心查询与规则不依赖 LLM。

### P7.4 统一输出

```json
{
  "query_id": "QUERY_001",
  "segment_id": null,
  "as_of_date": null,
  "knowledge_time_mode": "retrospective",
  "road_context": {},
  "inspection_history": [],
  "maintenance_history": [],
  "retrieved_clauses": [],
  "retrieved_cases": [],
  "candidate_treatments": [],
  "excluded_treatments": [],
  "rule_trace": [],
  "missing_information": [],
  "conflicts": [],
  "evidence_sources": []
}
```

**产物**：`src/pavement_knowledge/retrieval/`（structured、graph、text、case、similarity、fusion、query_parser）、`reasoning/rule_engine.py`、`configs/retrieval_weights.yaml`、索引构建脚本及版本清单；`results/retrieval/retrieval_examples.jsonl`、`rule_inference_examples.jsonl`、检索报告。

**验收**：真实查询可追溯至源行/原文；验证精确数字、跨年、同义词、空值、时间过滤、相似度边界、规则阈值及未知/冲突；检索缺失时返回明确状态；外部服务失败不伪造响应。至少提供一个真实道路查询、一个工法查询、一个案例检索和一个冲突示例；规则示例若仅为测试规则必须标记 synthetic。

## P8 知识层评价与消融（科研实验）

**输入**：P7 可运行方法、独立标注评价集；完整设计见 `docs/research_plan.md`。

- [x] 建立约250条评价问题（目标而非硬性样本数）：道路事实30、历年状态30、养护事件30、规范工法40、案例40、多条件规则40、多跳20、缺失冲突20。实际数量取决于资料与标注能力。
- [x] 每题保存问题、类型、难度、标准答案、相关证据 ID、as-of、相关性标签、工程组、审核状态。SQL/Cypher 可用于生成初始事实标签，但需独立原文抽查；规范适用性和案例相关性需独立工程规则或人工审核。
- [x] 设开发/测试集，锁定正式测试集，按工程组与空间区间防泄漏，按任务设置跨道路/时间检索；禁止用待测相似度自身定义标准相关性。
- [x] 图谱质量：抽样实体/关系/属性准确性、覆盖率、来源完整性、时序/空间一致性、重复率、冲突识别率；明确分母与样本量，结构校验不等于语义正确。
- [x] 文本检索：BM25、Dense、Hybrid 同语料对比，Top-1/3/5/10 Precision、Recall、MRR、NDCG；保存逐题排名与计时。
- [x] 完整系统：Hybrid、+KG、+Case、+KG+Case、+Rules，单独评价新增知识源覆盖与规则准确性；语料差异不能冒充算法创新。
- [x] 案例消融：语义单独、数值单独、逐步加入病害/结构/交通与历史/语义；另做逐维移除、等权重与经验权重、覆盖修正、硬过滤、工程组去重和图谱相似度（可选）的对比。
- [x] 权重敏感性：在开发集改变权重及覆盖阈值、归一化权重，冻结方案后测试；固定随机种子及配置。
- [x] 规则：适用、不适用、信息不足、冲突的混淆矩阵、宏平均 F1、逐状态准确性；单独统计必要条件漏拦截及证据正确性。
- [ ] 可选知识问答：同一 LLM、固定提示/生成参数，比较无外部知识、文本、+KG、+Case、+Rules；评价事实正确性、规范一致性、证据精确/完整、无支持声明、正确拒答及冲突识别；LLM judge 不作唯一依据。
- [x] 自动输出真实实验图表（检索性能、Top-K、权重敏感性、消融、规则混淆矩阵、典型子图及错误案例），SVG/PDF/高分辨率 PNG。记录均值、离散程度、样本数、可行时按工程组 bootstrap 置信区间；不填演示数据冒充实验结果。

**产物**：`data/benchmark/benchmark.jsonl`、分割清单、标注规范；`src/pavement_knowledge/evaluation/`（benchmark_builder、graph_quality_eval、retrieval_eval、case_retrieval_eval、rule_eval、qa_eval、ablation_study、sensitivity_analysis、plot_results）；`results/evaluation/`（逐题结果、metrics.csv、ablation_results.csv、sensitivity_results.csv、error_cases.jsonl、figures/、evaluation_report.md）。

**本次记录**：冻结 268 道题，完成回顾性对比与严格历史可用性核验。工程严格历史效果的分母为零，案例独立标签和规则情景采用原始资料与独立规则。规则误放行和多跳路径截断已留有可复现错例。详见 [P8 验收报告](../results/evaluation/evaluation_report.md)。

**验收**：所有指标可由逐题数据与配置重算；固定正式测试集与工程组；明确未审核/样本不足的指标，绝不报告虚假高准确率；相同配置重跑结果在预期误差内一致；图表与实际统计一致。

## P9 知识服务接口及轻量演示

**输入**：经过验收的检索、规则和知识数据版本。P9 可后置，优先完成科研实验。

- [x] 使用 Pydantic 统一输入/输出及错误状态、source IDs、as-of 参数；核心 Python 函数与 FastAPI 路由共享实现。
- [x] 提供 `get_segment_info`、`get_inspection_history`、`get_distress_history`、`get_structure_info`、`get_traffic_history`、`get_maintenance_history`、`get_treatment_info`、`get_cost_reference`、`retrieve_standard`、`retrieve_similar_cases`、`retrieve_knowledge_graph`、`check_applicability`、`get_knowledge_context`、`get_source_evidence`。
- [x] 支持参数校验、分页、限量、错误与空值处理、数据库连接配置；预留未来 LangChain Tool/LangGraph 节点接口，不实现完整 Agent。
- [x] 轻量演示（FastAPI 同源页面）：道路档案与历年状态、病害/结构/交通、养护案例、知识图谱、规范工法检索、案例检索、规则命中、实验统计。界面从真实服务获取数据，不使用假数字冒充系统结果。
- [x] 实现全流程 CLI、增量更新、可复现构建、版本检查、日志、README、API 使用示例、数据库初始化/维护说明、测试及依赖锁定。

**产物**：`src/pavement_knowledge/api/`、`schemas/`、`app/`（可选）、`docs/api_documentation.md`、README、`.env.example`、集成测试及最终交付报告。

**本次记录**：14 项 HTTP 操作、Chrome 实测和 73 项自动测试通过，P8 的规则与多跳缺陷已在冻结题集复测通过。[最终交付报告](../results/delivery/delivery_report.md)

**验收**：从真实路段 ID 到状态、案例、规则及原始证据的链路可运行；无数据/无规则/数据库不可用时明确报错或返回状态；全流程命令和启动方式可复现；无硬编码密钥；本期无性能预测或优化模块。

## 数据质量专项清单（来自现有汇总文件，必须回查）

| 问题 | 处理要求 |
|---|---|
| 广云2020表含2022/2023养护标注；云罗2020表含2022–2024标注；新阳东2020表含2022/2023标注 | 记录回填现象，施工/检测日期与资料可用时间分别核查，避免未来信息泄漏 |
| 云罗和河惠莞历年车道覆盖变化 | 保留全量车道及共同 A/B 可比集合，PQI/PCI 区分覆盖范围 |
| 广云沥青/水泥分类在 K52+373 至约 K53+400 变化 | 保留年度原分类，结构变更与录入误差待核实 |
| 2020年部分 MQI/BCI 整列无值；新博缺2021/2022 MQI | 保留缺失，不能填零 |
| 河惠莞 MQI 64对同桩号均标“上行”，下行标签从K273+000出现 | 待原表核实方向，不强行匹配 |
| 云罗 S51 2023 MQI 上行 K48+997–K49+207 TCI=-7.14（AA38） | 标记异常，保留原值 |
| 河惠莞瓦溪大桥上行总面层9cm，与4.5+5.5cm分层描述矛盾 | 保存两个值和冲突标记 |
| 云罗 G2518 缺2020/2021独立交通；2022下行 K335+796–K345+928 59201辆/日（K33） | 缺失/异常核查，不默认为真实车道流量 |
| 新阳东/西2018–2023交通为同一全段汇总；新阳西2024断面覆盖自K669+370 | 保存来源粒度，未覆盖区间留空，不伪造独立数据 |
| 新博2024/2025 UHPP同一区间；新阳东 Novachip MQI 2022与PQI/PCI 2023部分重叠 | 候选重复/年份冲突，不自动决定施工年 |
| 河惠莞历史养护列为空、所有基础表最近一次全线大修年为空 | 未知，不代表从未养护 |
| UTAC 参考单价单位 m1，A.1-5交通等级标题/表内矛盾 | 标注待审，不擅自修正，不启用相关规则 |
| 缺施工合同、工程实际结算价和确切日期，2025缺后续年度检测 | 保留不确定性，限制案例使用范围，列出补资料需求 |

## 阶段报告模板（每阶段执行后更新 docs/progress.md）

- 阶段及代码/配置版本：
- 已实际完成任务与执行命令：
- 输入文件及数据版本：
- 输出文件路径及真实统计：
- 测试命令与通过/失败/未运行数量：
- 抽样核验及证据：
- 异常、缺失、冲突、未审核事项：
- 验收结论（通过 / 部分通过 / 未通过）及理由：
- 下一阶段依赖与待用户确认事项：

## 知识层深化任务

> 依据：[知识层深化研究设计](knowledge_layer_research_design.md) 与根目录 [AGENTS.md](../AGENTS.md)。  
> 准则：所有勾选均须对应真实落盘产物与测试运行；涉及外部专家复标、缺失正本规范或施工台账可用日期的事项显式标记 `[BLOCKED]`，绝不虚构完成。

## P10 科研基线冻结与独立评价协议
- [x] 核查仓库全部文档、配置、本体、源代码与 P0—P9 历史结果，确认 `.git` 状态并建立 SHA-256 基线快照清单（`results/research/baseline_validation/baseline_manifest.json`）。
- [x] 梳理已完成能力与待补科研工作矩阵，登记交接摘要与实际仓库细微差异（`results/research/baseline_validation/capability_gap_matrix.md`）。
- [x] 在隔离输出下复核 P8 离线指标重算、P9 缺陷回归与全量现有测试（74 项），确保旧目录（`results/evaluation`、`results/delivery`）字节级未改动（`results/research/baseline_validation/reproduction_report.md`）。
- [x] 冻结独立评价协议（[independent_evaluation_protocol.md](independent_evaluation_protocol.md)）、标注手册（[research_annotation_guidelines.md](research_annotation_guidelines.md)）、预注册配置（`configs/research/protocol.yaml`）及 P8 近重复排除表（`data/benchmark/research/historical_exclusion_registry.json`）。
- [x] 完成外部待补资料与审核请求清单（`results/research/baseline_validation/external_material_requests.md`）。
- [x] 运行 32 道仅开发集（`dev`）多源关联先导实验（覆盖检测→结构、检测→交通/MQI、检测→养护事件、历年检测），验证原表独立核查契约与指标流水线（`results/research/baseline_validation/pilot_observations.jsonl`）。

## P11 多源时空关联专项研究（RQ1）
- [x] 复用 `alignment/spatial.py` 与 `alignment/temporal.py`，实现 `E1-0`（精确桩号+同年度）、`E1-1`（最近桩号，开发集选定距离阈值）、`E1-2`（区间重叠）、`E1-3`（+方向兼容）、`E1-4`（+车道与粒度约束）、`E1-5`（+类型特定时间语义、冲突与可用性门控）及统一时间条件单因素消融。
- [x] 构建 300 道分层关联评价集（检测→结构 70、检测→交通/MQI 60、检测→养护事件 90、历年可比检测 80；严格按 `dev`/`test` 路段与空间块隔离，区分自然随机样本与困难边界样本），全部候选回查原表定位（`data/benchmark/research/alignment_benchmark.jsonl`）。
- [x] 输出 `accepted` micro/macro P/R/F1、五态 Macro-F1、跨方向/跨车道错配率、时间误关联率、漏配率、冲突识别 F1 及组级 Bootstrap 95% CI（`results/research/spatiotemporal_alignment/`）。
- [x] 生成方法对比图、错配分类图、覆盖率—召回权衡图及不少于 3 个原表单元格核查错例分析。

## P12 知识图谱表达与确定性知识派生（RQ2）
- [x] 审计 23 类实体、31 类关系与 `Q01`—`Q14` 模板，建立能力问题分类并区分“原始事实缺失 / 图谱投影缺失 / 查询截断未返回”。
- [x] 建立派生规则注册表（`ontology/rules/derived_knowledge_rules.yaml`）与确定性推理器（`DK01` 可比观测、`DK02` 观测变化、`DK03` 重复病害、`DK04` 新记录病害、`DK05` 期间事件候选、`DK06` 记录冲突、`DK07` 规范信息缺口），严格保留前提 ID、源 ID、单位与双时钟门控。
- [x] 实现 DuckDB SQL 与 Neo4j Cypher 等信息量查询集及文本基线对照（`E2-0` BM25、`E2-1` Dense、`E2-2` Hybrid、`E2-3` SQL、`E2-4` Cypher、`E2-5` Cypher+DK、`E2-6` SQL+DK、`E2-7` 多源服务）。
- [x] 在多跳题与派生题（含正例、反例、缺失、冲突、严格历史阻断）上评测路径命中、结论 P/R/F1、状态 Macro-F1、100% 证据可追溯率及 P50/P95 延迟（`results/research/graph_reasoning/`）。

## P13 两级养护案例检索方法深化（RQ3）
- [x] 审计父/子案例、候选工程组、空间块与养护前特征隔离，验证排序零后测特征泄漏。
- [x] 抽取 50 道查询案例（与 P16 共用分层划分），合并多方法 Top-K 与困难/随机候选生成匿名盲审候选池（`results/research/case_retrieval/labeling_pool.jsonl`）。
- [x] 分层保存原表客观多维代理参考（`raw_workbook_proxy_rubric`）与待外部道路工程专家复标队列（`[BLOCKED: independent_engineering_review]`）。
- [x] 实现 `E3-0`（单一 PCI/PQI）、`E3-1`（标准化数值/Gower 距离）、`E3-2`（养护前文本向量）、`E3-3`（六维无覆盖惩罚无去重）、`E3-4`（+覆盖修正）、`E3-5`（+硬去重默认基线）、`E3-6`（+任务相关权重）、`E3-7`（+MMR 多样性排序）及 `固定权重+MMR`、$\alpha$/阈值敏感性。
- [x] 输出 nDCG@5/10、工程组 Recall@10、同组冗余率、Pareto 权衡图、缺失退化曲线及评分分解（`results/research/case_retrieval/`）。

## P14 规范知识关系与检索深化（RQ4）
- [x] 复核冻结语料的 9 份资料、2,675 条款及 4,001 索引块。误标农村公路文件与待审附录保持隔离。另取得交通运输部 `JTG 5210-2018` 中文正本，已核验封面及 56 页文件哈希，OCR 正文与适用范围审核后另建版本。
- [x] 继承条款关系 Schema，导出 735 条可追溯候选及人工待审表。依预注册要求，缺独立审核凭据的关系不启用，已在 Neo4j 暂挂此前导入的 701 条关系。
- [ ] `[BLOCKED]` 独立人工原文抽核、启用合格关系并在未接触题上验证。已提供含原文摘要指纹的逐条待审队列。
- [x] 补齐每跳审核状态复验与 6,000 字共同预算。保留 P14 原始结果并另存 40 题、6 方法的修正回归记录，版本范围与预算违规均为 0。详见 `results/research/standard_retrieval/resumed/`。

## P15 问题驱动的自适应多源知识融合（RQ5）
- [x] 继承确定性路由草稿，将触发词接入配置，输出任务通道、子问题和前件核查。受支持的明确指标比较用原表观测核实，复杂或未知前件保留条件性结果。
- [x] 知识上下文增加可选 `fixed`、`adaptive` 策略，提供统一证据键、冲突组、规则依据配额以及 `route_trace`。旧接口默认策略通过回归。
- [x] 运行 E5-0 至 E5-6 对照和模块消融。59 道开发题产生 555 条观察，复跑零执行错误。等信息量 SQL/Cypher 参见 P12，综合 SQL 替代结果单列探索。指标、配对区间和科研图保存于 `results/research/knowledge_fusion/`。
- [ ] `[BLOCKED]` 在新封存并独立审核的综合题上完成 RQ5 正式检验。

## P16 独立 Benchmark 与可信性评价（RQ6）
- [x] 登记 300 道题，200 道继承专项题用于回归，100 道新题的字面答案先读原表后封存。新题测试 70 道，覆盖单事实、回顾性年度值和 PSSI 空白。独立现场冲突真值保持待补。
- [x] 冻结回归配置和输入哈希，执行 111 道继承测试题的融合对照、22 道派生回归及组级配对 Bootstrap。报告声明分组键检查与实际正例条款重叠，保留协议缺口。
- [ ] `[BLOCKED]` 对未接触的综合评价题完成盲审、语义近重复排除及一次性正式主比较。已知题复跑与新原表字面核查分别计量。
- [x] 在隔离输入和索引上执行 T1—T6，共 497 条观察。修复两项严格时间边界漏拦并存档修复前记录。另执行 22 道条件题 × 3 种策略，对外保护旧引擎未核实的条件结论。
- [x] 输出 `validation_report.md`、`blockers.md`、逐题数据、运行配置和科研图表（`results/research/credibility_and_robustness/`）。

## P17 科研成果整理与可复现交付
- [x] 输出主张—证据矩阵，区分 `supported`、`not_supported`、`exploratory`、`blocked`，按本次审计纠正继承报告的证据口径。
- [x] 整理第 1—7 章支撑、科研图表与 3 组真实工程查询（含新博 K885+800 回顾性信息不足及严格历史拒绝）。
- [x] 输出研究摘要、复现、边界、交接及最终版本文件，回放旧 14 项 API 与 34 个 Demo 资源，保存全量测试日志，更新 `PROJECT_CONTEXT.md` 和进度文档。
