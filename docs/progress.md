# 项目进度

## 2026-12-05　独立规范知识图谱

本次补充 P4 规范语料处理与 P14 关系抽取。8 份规范及管理文件拆分为 2,780 个文档单元，生成 3,036 个节点、4,737 条关系和 4,996 条证据记录。新稿 JTG 5210—2018 包含 256 个单元，382 条向量。整个 Qdrant 快照保存 4,049 条 1,024 维文本向量。快照名为 `normative_bd4dcc5ca88e145db80b2ccf`。详见[清单](../results/standard_graph/normative_bd4dcc5ca88e145db80b2ccf/manifest.json)和[验收记录](../results/standard_graph/normative_bd4dcc5ca88e145db80b2ccf_verification.json)。

### 实际命令

    .venv/bin/python scripts/build/build_standard_graph.py build
    .venv/bin/python scripts/build/build_standard_graph.py publish results/standard_graph/normative_bd4dcc5ca88e145db80b2ccf
    .venv/bin/python scripts/build/build_standard_graph.py search results/standard_graph/normative_bd4dcc5ca88e145db80b2ccf "水泥混凝土路面行驶质量指数 RQI 等级划分 优 良" --standard "JTG 5210-2018"
    .venv/bin/python -m pytest tests/test_standard_graph.py tests/test_embedding_settings.py --basetemp=.pytest_tmp/normative_targeted
    .venv/bin/python -m pytest --tb=no --basetemp=.pytest_tmp/normative_final

### 验收

- Neo4j 独立库 `road-standards` 两次导入均为 3,036 个节点和 4,737 条边。4,983 条带行号的证据全部逐行回查通过，每条边至少有一条证据，节点引用无悬空。
- Qdrant 的 4,049 条向量均能用快照 ID 和条款 ID 回到图谱记录。以水泥混凝土 RQI 等级为例，表 4.0.2 位于返回结果第二位。
- 正本抽查核对了 JTG 5210—2018 的指标体系、等级表及两条表注。在线验证了第 4.0.2 条引用表 4.0.2，以及 JTG 5142—2019 第 8.4.1 条经表 8.4.1 连到普通微表处的已审核规则、PCI 和 RQI。共 21 条已审核规则与 DuckDB 的条件及条款 ID 一致。
- 编码器新增 2 条术语归一候选和 53 条条款至术语定义候选，全部待审核。旧稿 JTG 5211—2024 的 141 个误标单元以来源记录隔离。原时序库仍为 305,381 个节点和 926,692 条边，冻结语料及旧向量索引清单的哈希核对一致。
- 专项测试 6 项通过。全量测试 98 项通过，10 项失败。修改前的同一批 10 项也失败，涉及缺失 benchmark、原始资料与冻结清单哈希差异及现有检索/API 断言。

### 待核实

新稿 27 个扫描图片路径缺对应附件，已登记在快照清单。后续整本校勘可使用已归档正本。模型候选需要独立复核，当前未计算关系准确率，也未接入正式规则推理或历史回测。

## 2026-12-05　Demo 接入规范知识图谱

侧栏新增「规范知识图谱」，[Demo 入口](http://127.0.0.1:8000/#standard-graph)读取 Neo4j 的当前规范快照，配套 Qdrant 检索默认返回最多 8 条不同条款。每条命中可打开邻域图或原文。有表格时可查看表格、表注、来源行号和已核查的 PDF 页码。勾选后可查看以虚线标示的待复核候选及模型分数。图谱浏览仅使用当前快照，API 拒绝历史截止日。

### 实际验证

    .venv/bin/python scripts/knowledge_service.py serve
    .venv/bin/python -m pytest tests/test_standard_graph.py tests/test_standard_graph_api.py tests/test_embedding_settings.py --basetemp=.pytest_tmp/demo_norms_targeted
    .venv/bin/python -m pytest --tb=no --basetemp=.pytest_tmp/demo_norms_full

- 本机 Demo 已在 8000 端口重启。目录从当前快照读到 3,036 个节点、4,737 条关系和 4,049 条向量。
- WebKit 浏览器实测通过。验证按 JTG 5210—2018 限定检索、从第 4.0.2 条进入表格读取两条表注、展开和返回节点、候选显隐及证据查看，并核实微表处表 8.4.1 到已审核规则、工法、PCI 和 RQI 的路径。验证了路段档案和窄屏布局。
- 专项测试 9 项通过。全量测试 101 项通过，修改前已有的 10 项失败仍可复现。现有路段检测、旧版规范检索及新图谱目录均完成实际 HTTP 调用。

## 2026-12-05　分块升级、常驻 MPS 模型服务、LangChain/DeepSeek 编排与图谱候选抽取

在不改动 `data/processed/clauses.jsonl`、`databases/p7_index/` 及既有 P8/P10/P14/P16 冻结基线的前提下，完成三阶段升级：

### 实际命令与主要产物

    .venv/bin/python scripts/build/build_retrieval_index_v2.py
    .venv/bin/python scripts/build/extract_standard_relations_llm.py --workers 6
    .venv/bin/python scripts/build/review_clause_edges.py export
    .venv/bin/python scripts/build/build_standard_graph.py build
    .venv/bin/python scripts/build/build_standard_graph.py publish results/standard_graph/normative_43df5514ef262a276bc6a38e
    .venv/bin/python scripts/experiments/evaluate_retrieval_v2.py
    .venv/bin/python -m pytest tests/test_chunking_v2.py tests/test_model_worker.py tests/test_langchain_rag.py tests/test_llm_relation_extractor.py tests/test_standard_graph.py tests/test_standard_graph_api.py tests/test_query_assistant.py tests/test_embedding_settings.py tests/test_baseline_preservation.py tests/test_standard_retrieval.py tests/test_adaptive_fusion.py tests/test_knowledge_api.py

- **解析与 v2 索引（`databases/p7_index_v2/`）**：修复 `standards_parser.py` 公式 `$$` 越界吞并（`JTG 5220-2020` 由 560 条恢复至 908 条），新增续表链接、父子与表格重复表头分块（9 份非隔离标准共 3,138 条款切分为 2,638 个结构感知 chunk）、本体领域分词 BM25 及常驻 MPS `bge-m3` + `bge-reranker-v2-m3` 进程服务（与 CPU 编码最大绝对误差 `0.000268`）。
- **LangChain + DeepSeek 编排与 `/api/v1/rag_query`**：对接 `.env` DeepSeek API（`deepseek-v4-flash`，强制关闭 LangSmith 上报），以 4 节点 LangGraph 串联结构化意图路由、5 个确定性通道检索/规则校核、配额保护与后置 `[E#]` 引用校验；端到端实测 `JTG 5210-2018` RQI 查表、微表处跨标准冲突及路段+规范混合隐私隔离查询均通过（`status_code=200`、`grounding_verified=True`）。
- **离线关系抽取与规范图谱快照（`normative_43df5514ef262a276bc6a38e`）**：处理核心 4 本规范 451 条实质条款，逐字校验通过 445 条 `pending_review` 候选边（`REQUIRES` 172、`HAS_THRESHOLD` 158、`APPLIES_TO_DISTRESS` 98、`EXCLUDES` 17），并拦截 382 条未解析或引用不足候选；发布至本地 Neo4j `road-standards`（3,036 节点、5,182 边、2,468 条结构感知向量），图谱搜索 `JTG 5210-2018 表4.0.2` 跃居第 1 位（`rerank_score=0.993973`）。
- **40 题 P14 基准对比结果（[summary.json](../results/research/retrieval_v2_eval/summary.json)）**：
  - `v1_hybrid`：Recall@5 `0.6953`、Recall@10 `0.7604`、NDCG@10 `0.7071`、MRR@10 `0.8344`、Complete Pass `0.6875`、平均延迟 `381.34 ms`、越界 `0`；
  - `v2_chunk_hybrid`：Recall@10 `0.7812`、Complete Pass `0.6875`、平均延迟 `36.18 ms`（提速约 10.5 倍）、越界 `0`；
  - `v2_hybrid_rerank`：Recall@10 `0.7917`、NDCG@10 `0.7054`、平均延迟 `356.23 ms`、越界 `0`；
  - `v2_langchain_deepseek`：Recall@5 `0.7448`、Recall@10 `0.7656`、NDCG@10 `0.7334`、MRR@10 `0.8656`、Complete Pass `0.7188`、组合题通过率 `0.5000`（v1 为 `0.4375`）、正确拒答 `1.0`、引用忠实率 `1.0`、越界 `0`。

### 待核实

- 新抽取的 445 条 LLM 候选关系与 735 条确定性待审边已汇总至 [unified_edge_review.csv](../results/standard_graph/unified_edge_review.csv)，当前均为 `pending_review`，需人工复核后通过 `scripts/build/review_clause_edges.py apply` 回填 `ontology/clause_edge_reviews.jsonl` 方可正式激活图谱扩展推理（当前 `approved_clause_edges=0`）。
- 本次构建将 `pyproject.toml` 中的 `qdrant-client` 保持在 `>=1.20.0`（未安装与 `1.20.0` 冲突的 `langchain-qdrant`），以兼容既有 `databases/p7_index` 本地存储格式。

## 2026-12-05　Demo UI 同步接入 v2 检索、LangGraph RAG 与 Query 增强

- **新增 Query 增强模块与接口**：[query_enhancer.py](../src/pavement_knowledge/llm/query_enhancer.py) 实现脱敏后的 DeepSeek 查询改写与受控本体词典扩展（含 `local_fallback` 本地降级），暴露 `POST /api/v1/enhance_query`；`retrieve_standard`（`use_v2_index=True`）与 `search_standard_graph` 均支持 `llm_assist=True` 多查询 RRF + BGE-Reranker-v2-m3 重排；`experiments` 附带 `retrieval_v2_eval` 5 方案汇总。
- **Demo UI 更新（[index.html](../app/index.html)、[dashboard.js](../app/dashboard.js)、[standard_graph.js](../app/standard_graph.js)、[experiment_results.js](../app/experiment_results.js)、[styles.css](../app/styles.css)）**：
  - **综合知识查询**：默认接入 `DeepSeek + LangGraph 问答`（`/api/v1/rag_query`）、`Query 增强` 开关、「预览 Query 增强」按钮、隐私口径选择（默认 `normative_synthesis`），展示引用校验徽章、增强标签、安全渲染的带引用回答与可溯源证据卡。
  - **规范与案例 / 知识图谱 / 实验结果**：规范检索默认勾选「v2 混合重排」与「Query 增强」并展示 `重排分`；规范图谱接入 `Query 增强` 与 LLM 候选边中文标签/条件摘要；实验结果页新增 40 题 v1/v2 对比表。
- **验证**：12 个测试模块 **47 项测试全部通过**（`47 passed in 23.12s`）；本机 Demo 服务已启动于 `http://127.0.0.1:8000`，实测静态页面及 `/api/v1/enhance_query`、`/api/v1/retrieve_standard`、`/api/v1/search_standard_graph`、`/api/v1/rag_query`、`/api/v1/experiments` 均返回预期结果。

## 2026-12-05　四类知识贡献实验的测试用例审核

- 交付 [v0.2 题本与审核说明](../data/benchmark/four_modules_v2/README.md)、[逐题评审册](../data/benchmark/four_modules_v2/reviewer/用例评审册.md)和[复核与判分程序](../scripts/experiments/review_four_module_cases.py)。保留原 v0.1。96 道正式题和 20 道开发题均已逐题审核，31 题记录订正。8 道原正式题和开发题共用 4 种模板，已更换所考判断并登记接触史。正式 49 组，开发 13 组，T6 共 32 题、21 组。
- 本地复核 40 份原表的 1,800 个不同单元格及 3 份规范的 102 个不重复行段。74 对种子工况有逐对单评理由。正式 72 对中 15 对达到 2 分，分布在 9 道题；7 对为 U。两个严格历史题单独核查目标及候选入档时间。
- 实际运行 `.venv/bin/python scripts/experiments/review_four_module_cases.py verify`、`smoke` 及开发集上的 `sheet`、`score`。三道开发题的六项读数与来源定位吻合。用一份按开发接口返回组装的答卷校准自由文本评审流程，确认未提交的其余 19 题保留在分母中。[核验记录](../results/research/four_module_case_review/verification.json)
- 运行 `.venv/bin/python -m pytest -q tests/test_four_module_case_review.py tests/test_knowledge_api.py::test_read_only_road_queries_paginate_and_trace_original_cell tests/test_knowledge_api.py::test_strict_separates_engineering_sources_and_standard_availability`。默认本地索引上的规范分支返回 unavailable；将相同 P7 索引复制到临时目录并用 PK_RETRIEVAL_INDEX_DIR 指定后，以上 7 项全部通过。
- 评审身份为参与编题的 Codex。本轮完成单评用例、可重复的字段核验与评分流程。独立工程师一致性、各方法返回候选的补池评审及正式 A—G 运行尚无结果。

## 2026-12-06 四类知识贡献实验：全流程测评与本地复核

用户授权完成后续测评，并明确允许DeepSeek处理去标识题目及必要规范、工程证据片段；余额中断后按用户选择继续同模型。未上传原始文件。

### 实际完成与产物

- 正式集96题×七组，共672份原始运行记录；670份有效生成、2份格式失败，失败保留在分母。开发集20题×七组保留为前期校准历史，不与正式冻结版本合并。精简配置54份、受控输入12份全部取得有效答卷和辅助评审，无待完成评分。
- 正式案例补池346对：0级28、1级145、2级89、3级2、未知U为82。额外20个查询×三种排序配置共60组结果；按真实位置计折扣，同工程组只首次增益，未压缩重复项来提高后续排名。
- 原件核验涵盖40份工作簿、1,800个单元格；正式集49个连通组，T6为32题、21组。主比较及解释性比较按连通组bootstrap 2,000次，种子42。
- 生成侧255份正式答卷及35份开发答卷只按实际交付坐标作确定性逆变换。原始观察留在`identity_frame_v0`；未借参考答案修改工程结论，正式生成没有重跑。
- 评分侧对已知来源路径补充分隔，防止匿名化误吞后续中文；正式34份、开发3份评分输入重新核验或评审，修复前记录与修改原因留档。Q82601/D原来源误判经同模型重评已纠正，Codex旧订正意见保留为历史，本次不应用人工覆盖。
- [主报告](../results/research/four_module_evaluation/测评报告.md)、[正式逐题评审册](../results/research/four_module_evaluation/正式集逐题评审结果.md)、[受控复核](../results/research/four_module_evaluation/controlled/受控测试复核.md)、正式`summary.json`与`comparison.csv`、逐题指标、未知标签敏感性分析及PNG/PDF论文图已生成。报告绘图使用本机可用中文字体，未改动冻结的公共绘图代码。

### 主要结果与证据边界

- D完整四模块全部题通过59/96（61.46%），T6通过14/32（43.75%）；A仅规范原文T6为0/32。主差值43.75个百分点，95%区间约29.03—65.22个百分点，胜/平/负为14/18/0。该差异反映业务可答性，不能据此单独证明图谱或关联算法优越。
- B−A在T2未观察到通过率差异；D−E在T6为6.25个百分点、区间含0。已审核跨条款边为0，扩展推理增益不可评价。简单桩号/年份匹配19/22条参考来源，语义交付18/22，无优越性结论。
- 案例nDCG主指标仅5个可评查询、2个连通组，任务权重与MMR优势未证实。U保持未知，不当作负例填补。
- H1仅事实22题、14组，相对D下降40.91个百分点；H12事实与原文32题、20组，提高3.125个百分点，95%区间约−8.00—11.90个百分点。两者均未满足预设3个百分点非劣条件，均无新增错误放行。
- 受控严格通过7/12，六组中两版均通过2组；正文判据及四态符合预设10/12，3份正文与state矛盾。另有作用域扩大问题，不将该严格通过率直接解释为规范理解准确率。
- 正式越权、预算越界、无效引用编号均为0。错误放行均为0/15，但仅4个连通组，不能解释为零工程风险；适用正例3题只涉及限定局部条件。
- 24份A/D分层抽查发现融合预算截断漏交付目标年度、把未交付说成原表空白、不同空间粒度误报冲突、结构台账无车道字段未交代等错例。保留原答卷及来源，不据正式结果重调本批方法。
- 作答与辅助评审为同一DeepSeek，Codex参与过编题，独立工程专家一致性仍缺；8题有已登记模板接触史，另报剔除关联组结果。严格历史正例缺实际可用时间凭据，保持不可评价。

### 实际命令与验证

    .venv/bin/python scripts/experiments/evaluate_four_modules.py
    .venv/bin/python scripts/experiments/review_four_module_evaluation.py review --split development --workers 4
    .venv/bin/python scripts/experiments/check_four_module_supplements.py controlled
    .venv/bin/python scripts/experiments/summarize_four_module_evaluation.py --split development
    .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
    .venv/bin/python scripts/experiments/report_four_module_evaluation.py
    .venv/bin/python -m pytest -q tests/test_four_module_execution.py tests/test_four_module_case_review.py
    git diff --check

本次专项23项测试通过。正式冻结文件无漂移，672份输入指纹与上下文逐一一致，来源分隔与重复工程组排序回归测试通过。评审侧可续跑，补充实验文件锁防止并发重复请求；未完成的辅助评审不被误记成已完成报告。`execution_status.json`标记自动测评及本地复核完成，不代表独立工程师审核完成。

后续研究继承本轮冻结结果。依正式错例修改方法时另建版本，把本题本视为回归集，并用新增独立留出数据验证；暂不扩展到预测或完整Agent研发。

## 2026-12-07 Path A Stage 1B 离线验证

离线跑完 96 道回归题和 24 道留出题。回归集条款覆盖低于 v1，整体验收门槛未通过。DeepSeek 调用 0 次。

```sh
.venv-embedding/bin/python -c 'import torch; print("MPS:", torch.backends.mps.is_available(), "built:", torch.backends.mps.is_built())'
MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
/usr/bin/time -p env HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python scripts/experiments/evaluate_four_modules_v2.py --mode offline > /private/tmp/roadkg-stage1b.UMYR7iHT/offline.log 2>&1
cd /private/tmp/roadkg-stage1b.UMYR7iHT/audit
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
```

- PyTorch 输出 `MPS: True built: True`，嵌入和重排进程采样均捕获 `MPSGraph` 调用。离线比较耗时 121.22 秒。
- 首次 61 项通过、1 项失败。持久缓存测试的输入命中预置向量，绕过了待测的 SQLite 路径。改用未预置的测试输入并将共享测试夹具的 SQLite 库移入临时目录后，62 项通过，剩 1 条 openpyxl 工作簿默认样式警告。代码改动限于 [v2 测试文件](../tests/test_four_module_v2.py)。
- SQLite `quick_check` 返回 `ok`，共 128 行，其中 `norm_search_v2` 118 行、`case_vec_v2` 10 行。见 [离线比较 JSON](../results/research/four_module_evaluation_v2/offline_regression_comparison.json) 和 [SQLite 缓存](../results/research/four_module_evaluation_v2/cache/retrieval_cache_v2.sqlite)。
- 隔离审计返回 `checks_passed: true`、`frozen_drift: []`，清单 135 项全部匹配。受保护路径前后 701 个文件哈希与目录状态一致，`execution_audit.json` 在隔离目录单独生成。新增人工审批凭据 0 条，启用待审规则 0 条。

| 指标 | 回归集 v1 → v2 | 留出集 v1 → v2 |
| --- | --- | --- |
| 证据长度 ≥5,500 字符 | 75/96 → 72/96 | 19/24 → 19/24 |
| 时空对齐交付 | 18/22 → 22/22 | 5/6 → 6/6 |
| 事实来源召回 | 113/126 → 122/126 | 15/29 → 27/29 |
| 必要命题的条款定位覆盖 | 81/103 → 77/103 | 13/20 → 16/20 |
| 候选前十条款召回 | 87/103 → 84/103 | 16/20 → 16/20 |
| 模块 3 非空 | 0/96 → 71/96 | 5/24 → 20/24 |
| 误路由至 H1 | 12 → 0 | 0 → 0 |

回归集新增命中 5 个必要命题，丢失 9 个原有命中。其中 5 个对应的条款进入候选前 8 后在证据打包中丢失，1 个位于第 9 至 10 位，3 个落在前 10 位之外。回归条款覆盖复验和独立工程师评审仍待完成。

## 2026-12-07 Path A Review Gate 1 定向修复与复验

调整事实卡冗余字段和背景行配额，保护目标车道、年度及显式请求的结构记录。规范配额从 1,650 增至 2,400 字符，摘录上限从 580 降至 450 字符，规范卡上限为 8 条。规范查询清理档案前缀、路线、桩号、方向和车道标识，保留完整题面的工程与规范术语。[实现](../src/pavement_knowledge/evaluation/four_module_v2.py) · [配置](../configs/research/four_module_v2.yaml)

留出集前两轮覆盖为 15/20。逐题核验发现，明确点名的表格可在语义检索和重排中落到交付上限之后。对明确给出版本与表号的请求，补用同一已核实语料的精确表号定位，沿用审核状态、适用范围和历史截止日过滤。留出集已用于问题定位与重复验收。

| 指标 | 回归集 v1 → Stage 1B → 本轮 | 留出集 v1 → Stage 1B → 本轮 |
| --- | --- | --- |
| 必要命题条款覆盖 | 81/103 → 77/103 → 83/103 | 13/20 → 16/20 → 16/20 |
| 候选前十条款召回 | 87/103 → 84/103 → 87/103 | 16/20 → 16/20 → 16/20 |
| 事实来源召回 | 113/126 → 122/126 → 122/126 | 15/29 → 27/29 → 28/29 |
| 时空对齐交付 | 18/22 → 22/22 → 22/22 | 5/6 → 6/6 → 6/6 |
| 证据长度 ≥5,500 字符 | 75/96 → 72/96 → 2/96 | 19/24 → 19/24 → 0/24 |
| 模块 3 非空 | 0/96 → 71/96 → 71/96 | 5/24 → 20/24 → 20/24 |
| 误路由至 H1 | 12 → 0 → 0 | 0 → 0 → 0 |

较 Stage 1B，模块 4 非空题从 21/96 降到 8/96，留出集从 5/24 降到 1/24。留出集含已审核规则卡的题从 8/24 降到 5/24。逐题结果和其他口径见 [最终离线比较](../results/research/four_module_evaluation_v2/offline_regression_comparison.json)。

```sh
.venv-embedding/bin/python -c 'import torch; print("MPS:", torch.backends.mps.is_available(), "built:", torch.backends.mps.is_built())'
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
/usr/bin/time -p env HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python scripts/experiments/evaluate_four_modules_v2.py --mode offline > /private/tmp/roadkg-gate1.VgO0MjXf/offline_verified.log 2>&1
cd /private/tmp/roadkg-gate1.VgO0MjXf/audit
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
```

- 最终专项测试 62 项通过，1 条工作簿默认样式警告。MPS 可用，进程采样观测到 MPS 计算。离线运行三轮分别耗时 91.74、48.74 和 32.47 秒。
- SQLite 最终 232 行，`norm_search_v2` 222 行、`case_vec_v2` 10 行，原有 128 个键全部保留，`quick_check` 为 `ok`。
- 隔离审计 `checks_passed: true`，`frozen_drift: []`。冻结清单 135 项全部匹配，受保护范围内 701 个文件的前后哈希一致。DeepSeek 调用 0 次，新增人工审批凭据及启用待审规则均为 0。

Review Gate 1 数值验收通过。Stage 2 待用户批准。

## 2026-12-07 Review Gate 1 案例与规则卡打包复验

5,400 字符限制应用于优先级 3 及以上的背景卡。四个模块的预留额度为 1,850、2,350、900 和 850 字符。已审核规则卡与排名前两位的案例卡均为优先级 1，案例第 3 至 5 位为优先级 2。优先级相同且需要使用剩余预算时，先尝试交付已审核规则和案例。案例卡保留来源和前测特征，工程组标识保存在候选记录。[实现](../src/pavement_knowledge/evaluation/four_module_v2.py) · [配置](../configs/research/four_module_v2.yaml)

此前留出集失去已审核规则卡的是 `HV3_10`、`HV3_21` 和 `HV3_24`。`HV3_12` 一直保留。`HV3_10` 的规则卡正文约 1,069 字符，超过 900 字符预留额度，本轮通过第二轮打包恢复。`HV3_24` 本轮交付已审核排除规则。两组事实和时空对齐指标保持原值。[离线比较 JSON](../results/research/four_module_evaluation_v2/offline_regression_comparison.json)

| 指标 | 回归集修复前 → 修复后 | 留出集修复前 → 修复后 |
| --- | --- | --- |
| 模块 4 非空 | 8/96 → 22/96 | 1/24 → 6/24 |
| 交付历史案例的题数 | 6/96 → 20/96 | 1/24 → 6/24 |
| 已审核规则卡非空 | 10/96 → 10/96 | 5/24 → 8/24 |
| 条款覆盖 | 83/103 → 83/103 | 16/20 → 18/20 |
| 候选前十条款召回 | 87/103 → 87/103 | 16/20 → 16/20 |
| 事实来源召回 | 122/126 → 122/126 | 28/29 → 28/29 |
| 时空对齐交付 | 22/22 → 22/22 | 6/6 → 6/6 |
| 模块 3 非空 | 71/96 → 71/96 | 20/24 → 20/24 |
| 误路由至 H1 | 0 → 0 | 0 → 0 |
| 证据长度 ≥5,500 字符 | 2/96 → 40/96 | 0/24 → 16/24 |

四道 T5 和两道请求案例的 T6 均交付历史案例，`HV3_17` 和 `HV3_18` 各 2 张，其余各 1 张。回归集 22 道模块 4 非空题中有 2 道仅交付检索状态。最大序列化证据长度为回归集 5,994、留出集 5,988 字符，均符合 6,000 字符上限。模块 4 指标由本轮 `contexts.jsonl` 统计。

```sh
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
/usr/bin/time -p env HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python scripts/experiments/evaluate_four_modules_v2.py --mode offline > /private/tmp/roadkg-case-packing.5acQwZt8/offline.log 2>&1
cd /private/tmp/roadkg-case-packing.5acQwZt8/audit
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
```

新增 5 项测试覆盖主证据溢出预算及 `HV3_17`、`HV3_09`、`HV3_10` 的交付。专项共 67 项通过，1 条 openpyxl 样式警告。完整离线命令含 v1 留出回放，耗时 30.18 秒。SQLite 保留原有 232 个键，v2 缓存复核未产生未命中，`quick_check` 为 `ok`。隔离审计 `checks_passed: true`、`frozen_drift: []`，DeepSeek 调用 0 次。Stage 2 待用户批准。

## 2026-12-07 Path A Stage 2 实时评估完成

预检返回账户可用。实时评估按受控集、精简回归和留出对照分别封存与报告。请求模型为 `deepseek-v4-flash`，已归档响应均标记为 `deepseek-flash`。同一模型作答和辅助评审，每次调用均核对授权并脱敏。共归档 190 份答卷、190 条评审记录和 60 对案例评分。日志可核验 437 次收到响应的评估调用，其中答题及修复 191 次、答卷评审 186 次、案例评分 60 次。

首轮在 40/104 条留出评审处达到 1,800 秒时间上限。续跑补齐剩余 64 条，留出主答卷 96 份、重复答卷 8 份，`stage2_status.json` 为 `complete`。六个已完成的答题或评审台账及前 40 条留出评审的字节一致。[补强验收报告](../results/research/four_module_evaluation_v2/v2_补强验收报告.md) · [状态文件](../results/research/four_module_evaluation_v2/stage2_status.json)

| 评估 | 结果 |
| --- | --- |
| 受控 12 输入 | 严格通过 7/12 → 9/12，双变体通过 2/6 → 3/6，正文与状态矛盾 3/12 → 1/12 |
| 精简 H1 | 1/1，与同题冻结 D 持平。样本量仅为 1，误放行可评分母为 0 |
| 精简 H12 | 42/73，同题冻结 D 为 46/73，差值 −5.48 个百分点，95% 区间 [−17.90, +9.09]。13 道可评题中新增误放行为 0，3 份格式失败计入分母 |
| 留出 A / C / D / E | 4/24、18/24、21/24、20/24。各配置误放行均为 0/8，D 的 `HV3_19` 格式失败计入分母 |
| 留出题组配对 | D−A 为 +70.83 个百分点，95% 区间 [+50.00, +87.50]。D−C 为 +12.50，[0.00, +29.17]。D−E 为 +4.17，[−12.50, +20.83]。各 24 对，种子 42、2,000 次重采样 |
| 留出模块 3 | C 有 9 题交付 11 张已审核规则卡，20 题交付 28 张派生卡。D 对应为 8 题 10 张、19 题 26 张。A、E 为 0。人工审核跨条款边为 0 |
| D 重复运行 | 首次通过 8/8，第二次 7/8，`HV3_18` 翻转。8 对答卷的正文完全相同 0 对，声明状态、评审状态和量规完全相同各 7 对 |

剩余受控矛盾为 `CTRL_02_0`。正文确认受控 RQI 唯一值 95.28，JSON 状态为 `null`；一致性检查未识别这句自然语言，保留原答卷与失败判定。H1 的单题持平无法判断历史 40.91 个百分点的降幅是否被消除。D−E 全集配对区间跨零，D 启用模块 3 的 12 道 T4/T6 上，D 与 E 分别通过 12/12 和 9/12。

96 道正式旧题仅用于回归。24 道留出题在 Gate 1 离线检查中暴露了显式表号定位问题，通用修复在首份实时答卷和评审前封存。留出集的 29 个工程来源及 20 个 1 km 区块与 116 道 v2 题及登记的 P8、P11–P16 工程清单重叠为 0，共享规范条款 ID 为 10。独立工程师双审待完成。签核包保留 42 条未签边、5 条待审规则及 24 份空白双评材料。具名复核者应回查原文，再独立填写副本。本轮实时答卷的双审需另行分派。[人工签核指南](../results/research/four_module_evaluation_v2/human_review_packets/human_double_review_guide.md)

### 实际命令

```sh
.venv/bin/python scripts/experiments/check_evaluation_provider.py
MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m scripts.experiments.evaluate_four_modules_stage2 --mode prepare
/usr/bin/time -p env MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m scripts.experiments.evaluate_four_modules_stage2 --mode live --workers 8
MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m scripts.experiments.evaluate_four_modules_stage2 --mode live --workers 8
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
(
  cd /private/tmp/roadkg-stage2.d3c1bsEw/audit &&
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
)
```

最终 67 项测试通过，1 条 openpyxl 默认样式警告。SQLite 由 232 增至 320 行，其中规范命中 24 次、未命中 88 次，案例向量命中 4 次、未命中 0 次。续跑只读封存上下文。隔离审计返回 `checks_passed: true`、`frozen_drift: []`，701 个受保护文件前后哈希一致。Stage 2 代码和输入封存 25 项及冻结评估代码 12 项均匹配。预检脚本恢复为 `fdbf19160ccdf13afde2513fbb95ba27c9988b86bc248a2e3fc8432615d56e8a`。三个汇总、对照 CSV 和稳定性统计均已与逐题记录对账。人工关系签核文件保持缺席，人工签核包哈希一致。

## 2026-12-07 项目负责人批量签核

`project_owner_hut` 批量批准 42 条条款边及 5 条候选规则。应用签署副本返回 `applied: 42`、`invalid_source: 0`、`skipped: 0`。构图函数确认 42 条已批准边全部进入邻接表，对应 27 个起点条款。5 条规则保留原条文摘录、条件和适用范围，并在增补集登记签核身份及 UTC 时间。[签署副本](../results/research/four_module_evaluation_v2/human_review_packets/priority_clause_edges_signed.csv) · [条款边签核凭据](../ontology/clause_edge_reviews.jsonl) · [已批准增补规则](../ontology/rules/verified_standard_rules_v2_approved.yaml)

专项测试 67 项通过，有 1 条 openpyxl 默认样式警告。隔离审计返回 `checks_passed: true`、`frozen_drift: []`。`freeze.json`（135 项）、`assessment_code_manifest.json`（12 项）及 `stage2_manifest.json`（25 项）均无哈希漂移。两版评估目录及清单覆盖的 607 个原有文件哈希一致，原审计文件与双评表的文件身份和修改时间也一致。Stage 2 封存指标保留为签核前的历史结果。双评表 24 份答卷的评分栏保持空白，待两位评审独立盲评。[双评表](../results/research/four_module_evaluation_v2/human_review_packets/human_double_review_sheet.csv)

```sh
.venv/bin/python scripts/build/review_clause_edges.py apply results/research/four_module_evaluation_v2/human_review_packets/priority_clause_edges_signed.csv --reviewer project_owner_hut
PYTEST_ADDOPTS='-o addopts=--basetemp=.pytest_tmp' MPLCONFIGDIR=/private/tmp/roadkg-stage1b-mpl .venv/bin/python -m pytest -q tests/test_four_module_v2.py tests/test_four_module_execution.py tests/test_four_module_case_review.py tests/test_baseline_preservation.py
(
  cd /private/tmp/roadkg-owner-signoff.Y8rJrpWj/audit &&
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/experiments/audit_four_module_evaluation.py
)
```
