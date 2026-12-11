# 知识服务与性能预测接口

默认监听本机 `127.0.0.1:8000`。首页为轻量演示，`/docs` 提供交互式接口说明，`/openapi.json` 提供机器可读契约。

## 启动

```powershell
uv sync --frozen
uv run --frozen python scripts/knowledge_service.py doctor
uv run --frozen python scripts/knowledge_service.py serve
```

沿用本地 Neo4j 库。数据库配置包括 `PK_DUCKDB_PATH`、`PK_RETRIEVAL_INDEX_DIR` 和 `NEO4J_URI/USER/PASSWORD/DATABASE`。本地模型位置和解释器通过检索 YAML 或 `PK_EMBEDDING_PATH`、`PK_EMBEDDING_PYTHON` 配置。根目录 `.env` 提供本机默认值，进程变量优先。DuckDB 使用只读连接，嵌入式 Qdrant 由一个服务进程持有。[环境配置模板](../.env.example)

Demo、P7 构建脚本和直接调试 `Retrieval` 都会读取这两项模型设置。路径支持绝对路径、`~` 和相对于项目根目录的路径。`PK_EMBEDDING_PATH` 指向含 `pytorch_model.bin`、模型配置和分词器文件的目录，`PK_EMBEDDING_PYTHON` 指向可导入 `torch` 和 `transformers` 的 Python。移动同一份模型或更换解释器路径后，已有 P7 索引可按模型权重指纹、语料和编码设置继续复用。当前检索使用 RRF，`PK_RERANKER_MODEL` 是预留项。

## 请求与响应

14 项知识操作均为 `POST /api/v1/{操作名}`，接受 UTF-8 JSON。常用字段包括 `text`、`segment_id`、`route_id`、`year`、`as_of_date`（YYYY-MM-DD）、`knowledge_time_mode`、`limit`、`page`。规则的数值条件在 `inputs` 中使用 `{"value": 6, "unit": "cm"}`，布尔及分类条件使用布尔值或字符串。

响应含 `status`、`data`、`source_ids`、`message`、`page`。列表位于 `data.items`，页码从 1 开始，单页最多 50 条，响应给出当前候选池的总数和 `has_next`。文本和案例在深度 50 的候选池中分页。图谱按锚点和模板分别限量。道路区间最多展开 50 个单元，图谱锚定最多 10 个单元。综合上下文使用单次限量，各类结果可用独立操作翻页。

- `ok` 有响应，`no_data` 当前时间或范围内无匹配数据。
- `partial` 综合查询缺少部分通道，其余可用证据仍返回。
- `unavailable` 本地依赖不可用，单通道调用返回 HTTP 503。
- `invalid_request` 参数无法通过校验，返回 HTTP 422。

`strict_as_of` 需要明确的截止日期。当前工程档案和案例缺少核实的资料可用日期时，接口会说明原因并停止返回相关历史证据。已审核条款还需满足发布与生效时间约束。回顾性数据保留原始年份、空间粒度和冲突状态。调用方提交的规则输入与自动取得的检测指标通过轨迹中的检测 ID 区分。

| 操作 | 主要参数 | 返回 |
| --- | --- | --- |
| `get_segment_info` | `segment_id`、`route_id` 或道路定位文本 | 单元与道路档案 |
| `get_inspection_history` | 道路定位，可选 `year` | 历年检测指标与口径 |
| `get_distress_history` | 道路定位，可选 `year` | 病害严重度、数量、单位 |
| `get_structure_info` | 道路定位 | 路面结构与区间覆盖率 |
| `get_traffic_history` | 道路定位和可选截止日 | 交通断面、年份及原粒度 |
| `get_maintenance_history` | 道路定位和可选截止日 | 历史养护标注、冲突及来源 |
| `get_treatment_info` | `treatment_id` 或工法文本 | 工法字典、别名 |
| `get_cost_reference` | `treatment_id` 或工法文本 | 参考费用、寿命与审核状态 |
| `retrieve_standard` | `text` 或 `treatment_id`，可选 `standard` | 条款、版次和排名 |
| `retrieve_similar_cases` | `case_id`、`features` 或单元条件 | 案例分项、覆盖率与过滤计数 |
| `retrieve_knowledge_graph` | 道路、病害或工法，可选 `hops`、`year` | 一至三跳路径与图服务状态 |
| `check_applicability` | 工法、`inputs`、可选 `segment_id` | 四态判定及逐条件轨迹 |
| `get_knowledge_context` | 综合问题、道路、案例或工法 | P7 四通道证据、缺失与冲突信息 |
| `get_source_evidence` | 已登记的 `source_id` 或 `locator` | 规范原文、来源登记或原始表行及单元格 |

### 独立规范图谱

Demo 的[规范知识图谱](http://127.0.0.1:8000/#standard-graph)读取 Neo4j 已发布的规范快照，并用同一快照的 Qdrant 语料检索。接口用于查阅当前快照，传入历史截止日会返回 422。待复核候选仅供查阅。

| 方法与路径 | 参数 | 返回内容 |
|---|---|---|
| `GET /api/v1/standard_graph_catalog` | 无 | 快照 ID、规范版本和可直接打开的示例 |
| `POST /api/v1/search_standard_graph` | `text`，可选 `standard`、`limit` | 按余弦相似度排序的条款，每个条款保留最高分片段 |
| `POST /api/v1/retrieve_standard_graph` | `node_id`，可选 `include_candidates` | 相邻节点、关系方向、证据和审核状态。候选默认隐藏 |
| `POST /api/v1/get_standard_graph_evidence` | `node_id` | 规范原文、行号、已核查的 PDF 页码、表注和文件哈希 |

检索返回的 `clause_id` 可作为图谱及证据查询的 `node_id`。图谱返回的已审核条件可沿表格、规则、工法及指标查阅。图谱在线而向量文件不可用时，目录会返回 `partial`，已发布的图谱节点仍可浏览。

`retrieve_similar_cases` 与 `get_knowledge_context` 的回顾性案例结果还提供养护标注年 `reported_year`、前后测年份 `before_eval_year` 和 `after_eval_year`，以及 PQI、规范 PCI、RQI、RDI、SRI、PSSI 的前测和后测值。技术状况指标的观测差采用案例库已记录的值。缺失值保留为 `null`，网页通过「可选显示列」展开。

路线 A 的综合查询可以在请求中指定 `retrieval_strategy: "adaptive"` 使用自适应路由，指定 `"fixed"` 使用同底层的固定通道。省略时使用 `"legacy"`。新策略返回 `route_trace`、`subqueries`、`evidence_groups`、`unified_evidence` 和 `derived_assertions`。可用 `reasoning_enabled` 控制派生通道，并选择 `case_ranker` 的 `E3-5`、`E3-6` 或 `E3-7`。条款扩展默认关闭，`clause_expansion_enabled: true` 只沿具有人工审核凭据的边遍历。新排序不适用旧 Platt 校准。

### OpenAI 辅助查询

在「综合知识查询」勾选「OpenAI 辅助」，或在 `POST /api/v1/get_knowledge_context` 的请求中设置 `"llm_assist": true`。默认沿用本地查询。服务使用 `.env` 的 `OPENAI_API_KEY`、`OPENAI_MODEL` 和 `OPENAI_BASE_URL`。地址应为支持 Responses API 的 `/v1` 根地址，省略地址时使用 OpenAI 官方端点。查询和汇总函数 `enhance_query`、`summarize_answer` 可以作为后续 Agent 的独立节点入口。

查询阶段只发送白名单中的领域词和是否指定位置、时间或案例的标记。补充词只进入规范检索。道路定位、条件判断和时间筛选使用原请求。汇总阶段使用相同的查询线索，并发送临时证据编号、类别和白名单内的主题词。最终的文本、数值、规则结论和引用均在本地从返回的证据生成。原始问题、原文、桩号、检测数值、真实来源编号和文件位置留在本地。

返回的 `data.llm` 含 `model`、`query_enhancement` 和 `answer`。`query_enhancement.terms` 记录补充词。`answer.items` 含摘要与来源，`answer.limitations` 保留缺失和冲突说明。`answer.model_status` 说明 OpenAI 是否参与摘要，取值为 `completed`（已参与）、`no_selection`（模型未选择证据）、`no_evidence`（证据为空，跳过摘要调用）、`not_configured`（缺少配置）和 `unavailable`（调用不可用）。模型未参与时仍展示可用的本地证据。单纯的档案查询跳过规范检索扩词。

综合查询识别到唯一管养路段后，可通过 `route_profiles` 返回所查的车道数和公路技术等级，通过 `route_maintenance` 按标注年、原始措施及状态汇总路线级养护标注。缺少可核实来源的属性明确提示未核实。使用「最近五年」等表述时，按截止日之前已结束的自然年计算窗口，12 月 31 日含当年。未指定截止日时用当天计算。养护标注保留冲突，并附可核查的来源。上述路线档案和标注目前仅用于回顾性查询。

可核实的条件前件示例为 `若2023年 RDI ≥ 90，校核微表处适用条件`，须同时绑定可定位的同车道原表记录。轨迹给出前件状态和检测来源 ID，未核实的前件只返回条件性校核。`legacy` 接口中显式假设的规则结果也标记为 `insufficient_information`，原假设分支判定保留在 `conditional_status`。规范原文总预算为 6,000 字，规则条款优先进入预算。超出预算的规则引文 ID 返回在 `route_trace.rule_evidence_omitted_by_budget`。

`GET /api/v1/health` 为连通性及索引快照检查，`GET /api/v1/catalog` 返回演示目录。`GET /api/v1/experiments` 的 `summary` 和 `figures` 保留 P8 冻结指标、旧科研图链接及 P3 Schema 图。新增 `research_topics` 供「实验结果」页按主题展示 P0—P17 图件、表格和出处。目录由 `configs/research_results.yaml` 维护，`/research/artifacts/` 仅读取目录中登记的研究文件。可从 `http://127.0.0.1:8000/#experiments` 直接进入，实验使用各自的冻结版本和数据口径。

`GET /api/v1/rrf_calibration` 返回当前索引对应的 RRF 校准参数。演示对无日期及版次限制的回顾性规范检索前 8 条结果，在开发集分数范围内显示「标注相关概率」。它估计条款命中 P8 已有相关标注的可能性。拟合使用开发题，验证使用冻结的测试题，标签未覆盖的条款按未命中已有标注计。校准报告保留样本数、Brier 分数和分箱频率。[校准评估](../results/delivery/rrf_calibration.json) · [逐条预测](../results/delivery/rrf_calibration_predictions.jsonl)

重建规范索引或更新条款有效范围后，先停止占用本地向量索引的服务，再运行 `uv run --frozen python scripts/experiments/calibrate_rrf.py`，完成后重启知识服务。

## 路面性能预测（Pred-S4）

在已安装 `prediction` 附加依赖的本地环境运行 `.venv/bin/python scripts/knowledge_service.py serve`。从 [性能预测工作区](http://127.0.0.1:8000/#prediction) 可查询下一年评分、运行缺项或指标覆盖情景，并核对原始检测记录和规范。服务使用本地 [Pred-S4 交付清单](../results/research/performance_prediction/pred_s4_delivery/manifest.json) 登记的 CPU 模型和 Parquet 快照。重建制品时，在具备 MPS 的项目环境执行 `.venv/bin/python scripts/prediction/package_pred_s4_delivery.py`。

| 方法与路径 | 主要请求字段 | 返回 |
|---|---|---|
| `GET /api/v1/prediction_catalog` | 无 | 模型、基准年、七条路线、两种模式的样例路段、实验预警阈值、JTG 5210—2018 PQI 权重、锁定测试摘要及 `/prediction/figures/` 图件 |
| `POST /api/v1/predict_performance` | `segment_id`、`text` 或 `route_id`，可按路线和桩号定位；`page` 从 1 开始，`limit` 为 1–50 | `data.items` 包含逐段预测、实测对照、规范适用性预筛及来源 |

```json
{
  "segment_id": "G0422_XINBO_UP_A_855300_855400",
  "as_of_year": 2024,
  "model": "M3+M1-Hybrid",
  "include_rule_preview": true,
  "knowledge_time_mode": "retrospective"
}
```

- `as_of_year` 支持 2023、2024、2025，默认 2024。模型还可选 `M3-KG-STMTN`、`M1+K1`、`M0a-Persistence`。2023 使用截至 2023 年结果拟合的模型，2024 和 2025 使用截至 2024 年结果拟合的模型。有合格基准年检测即可查询，缺次年检测的历史路段也可预测，其 `panel_row_id` 和 `target_year_observed` 为 `null`。
- `full_5` 输出五项点值、80% 共形区间、等级与预警，并按规范权重确定性合成 PQI。基准 PCI 有值且其余任一项缺测时切换到 `pci_fallback`，仅返回 `pci_standard` 预测，`pqi_forecast` 为 `null`。可提供 `force_mode: "pci_fallback"`，或在 `overrides` 中指定 0–100 的指标值，四项辅助指标也可传 `null` 模拟缺测。情景项会标记 `is_overridden`，并省略目标年实测误差对照。
- 响应项标记 `knowledge_kind: "model_prediction"` 和 `not_measured_fact: true`，实测轨迹及历史目标年对照标记 `engineering_fact`。可用 `source_record_ids` 查原表，`case_prior_ref_ids` 记录模型使用的 K2 参考。预测按年度截断，工程事实库以只读方式使用。
- 回顾性请求的 `as_of_date`（YYYY-MM-DD）所在年早于基准年时返回 HTTP 422。指定日期后只展示至基准年的实测轨迹。未指定日期且未修改基准输入时，才返回已有的目标年实测对照。严格历史截面缺日期时返回 HTTP 422，提供日期时因原表入档日期未经核实而返回 `no_data`。制品缺失或校验不符时返回 HTTP 503。
- `include_rule_preview` 默认开启，逐页最多预筛前五个路段，可用 `candidate_treatment_ids` 指定工法。服务以预测点值和基准年末前生效的已审核规则校核，返回适用、不适用、信息不足或冲突，以及缺失字段、条款出处和跨版本差异。预筛为辅助核验，现场条件和措施效果需独立证据。

## 真实调用示例

```powershell
$base = 'http://127.0.0.1:8000/api/v1'
$body = @{segment_id='S51_YUNLUO_UP_A_36400_36500'; year=2023} | ConvertTo-Json
$r = Invoke-RestMethod "$base/get_inspection_history" -Method Post -ContentType 'application/json' -Body $body
$sample = $r.data.items | Where-Object source_table_type -EQ 'PQI'
$sample | Select-Object rdi,source_record_id,source_locator
$evidence = @{source_id=$sample.source_record_id} | ConvertTo-Json
Invoke-RestMethod "$base/get_source_evidence" -Method Post -ContentType 'application/json' -Body $evidence
```

该单元 2023 年原表 V830 的 RDI 是 97.33。使用来源登记的工作簿、工作表与单元格组成定位符，也可直接复核该值。

以下请求用于 `check_applicability`。结构性补强的 6 cm 单层测试方案返回 `not_applicable`，并引用 JTG 5142-2019 第 10.1.2 条。

```json
{
  "treatment_id": "TRT_LOCAL_BASE_REPAIR_STRENGTHEN",
  "inputs": {
    "highway_grade": "expressway", "maintenance_stage": "structural_rehab",
    "pavement_type": "asphalt", "structural_strength_adequate": false,
    "treatment_thickness_cm": {"value": 6, "unit": "cm"},
    "layer_count": {"value": 1, "unit": "count"}, "structural_design_verified": true
  }
}
```

Python 工具使用 `KnowledgeService.invoke(operation, request)` 共享同一验证与业务实现。该接口及 `KnowledgeRequest.model_json_schema()` 可作为 LangChain Tool 或 LangGraph 节点的调用边界。用完调用 `close()`。

## 构建与维护

```powershell
# 查看全流程执行顺序
uv run --frozen python scripts/knowledge_service.py pipeline --to-stage 8 --plan

# 沿用 P0—P3，刷新规范、图、案例与索引
uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 4 --to-stage 7

# 使用冻结问题复测 P8 已知缺陷
uv run --frozen python scripts/experiments/retest_legacy_baseline.py
```

P5 采用幂等 MERGE，P6 回填后同步 Neo4j，P7 按语料、案例、模型与配置快照复用或更新索引。删除上游记录后须单独规划图谱清理。更新或命令行检索前先退出持有嵌入式索引的服务进程。阶段 8 的新评估写入 `results/evaluation_replay`。冻结输入变更时会明确中止，历史基线留在 `results/evaluation`。

可用 `doctor` 检查数据表、Neo4j 连通性及语料快照，模型权重与完整索引签名在实际打开索引时验证。Neo4j 暂停期间，结构化事实接口仍可使用。
