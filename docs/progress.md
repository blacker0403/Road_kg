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

## 2026-12-07 性能预测层 Pred-S0 与 Pred-S1（双模态面板构建、树模型与 K1/K2 验证）

知识层 v2 里程碑先归档于提交 `438d7a5`，随后修订 [AGENTS.md](../AGENTS.md) 正式授权路面性能预测层（`Pred-S0`—`Pred-S4`），在保持 `uv.lock` 及三份冻结清单字节不变的前提下，为 `.venv` 配置 `scikit-learn 1.9.1`、`scipy 1.18.1`、`catboost 1.2.10`（并核验 `.venv-embedding` 的 `PyTorch 2.6.0` `MPS: True`），完成 `Pred-S0` 零泄漏双模态面板构建、`Pred-S1` 统计基线与树模型验证及跨模型只读审查（`review-astra`）后的复跑修复。

### 实际命令

```sh
.venv/bin/python scripts/prediction/build_prediction_panel.py
.venv/bin/python scripts/prediction/run_pred_s1_validation.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-final-s1-pytest
git -c core.whitespace=cr-at-eol diff --check
```

### 主要产物与统计

- **零泄漏双模态跨年面板（[asphalt_panel_v1.parquet](../data/prediction/asphalt_panel_v1.parquet) · [panel_manifest_v1.json](../data/prediction/panel_manifest_v1.json)）**：
  - 采用标准非重叠百米网格且检测覆盖率 `>= 0.80` 筛选，移除广云 16 条跨边界重复引用过渡后，共 **53,490 条** 沥青路面相邻年度过渡（重复来源配对为 `0`，23 项因果与溯源核查全部 `0` 错误）：
    - `train`（基准年 2020—2022）：`30,078` 行（`Full-5` 可评 `21,719`、`PCI-Fallback` 输入 `7,363`、`Full-5` 输入但目标年缺分项 `996`）；
    - `val`（基准年 2023，即 `2023→2024`）：`11,706` 行（`Full-5` `8,926`、`PCI-Fallback` `2,780`、`452` 个 1 km 空间块、自然演变子集 `10,769` 行）；
    - `test`（基准年 2024，即 `2024→2025`）：`11,706` 行（`Full-5` 可评 `8,925`、`PCI-Fallback` `2,780`），写入独立 Parquet 行组封存，`Pred-S1` 只校验并读取 `train` 与 `val` 行组（`frozen_test_touched: false`）。
  - 全部 7 条路段实测 `JTG 5210-2018` 高速公路沥青路面 `PQI = 0.35*PCI_standard + 0.30*RQI + 0.15*RDI + 0.10*PBI + 0.10*SRI` 合成校验 MAE 均为 `0.00249–0.00255`。
  - 特征严格按 `as_of_year = t` 截断并分组为 `base`、`k1`（细粒度病害解耦、修补折减差 `patch_gap_t`、本体结构层厚度/改性胶结料、因果交通量及交通异常标记、区分确认车道养护/方向级未知车道候选/年份冲突）和 `k2`（结构边界门控纵向/跨车道邻域、排除同路线与同 1 km 块且 `after_eval_year <= t` 的历史案例衰变分位数先验）。
- **Pred-S1 验证集（`2023→2024`）评测结果（[pred_s1_report.md](../results/research/performance_prediction/pred_s1_validation/pred_s1_report.md) · [val_model_comparison.csv](../results/research/performance_prediction/pred_s1_validation/val_model_comparison.csv) · [val_paired_bootstrap.csv](../results/research/performance_prediction/pred_s1_validation/val_paired_bootstrap.csv) · [val_predictions.parquet](../results/research/performance_prediction/pred_s1_validation/val_predictions.parquet)）**：
  - 共归档 6 个模型 × `11,706` 行 = **`70,236` 条逐行验证预测**（含原始与折外 `2022→2023` 共形校准 80% 区间、`JTG 5210-2018` 等级及全历史/先验溯源指针）。
  - **统一 `PCI_standard`（全量 `n = 11,706` / 自然演变 `n = 10,769`）**：
    - `M0a-Persistence`：MAE `1.7619` / `1.5709`，RMSE `3.3241` / `3.0164`；
    - `M0c-RidgeAR`：MAE `1.7725` / `1.6342`，RMSE `2.5791` / `2.3331`；
    - `M1-Base`（CatBoost 仅历史指标）：MAE `1.6864` / `1.5378`，RMSE `2.5822` / `2.3501`，Skill_MSE `0.3966` / `0.3930`；
    - **`M1+K1`（+ 多源本体对齐知识特征）**：MAE **`1.5530` / `1.4077`**，RMSE **`2.4955` / `2.2413`**，$R^2$ `0.3993` / **`0.4911`**，Skill_MSE **`0.4364` / `0.4479`**，尾部退化 MAE `3.2714` / `3.0469`，校准后 80% 区间覆盖率 `PICP` 为 `0.8520`（宽度 `5.1415`）；
    - `M1+K1+K2`：MAE `1.5639` / `1.4086`，RMSE `2.5683` / `2.2954`。
  - **双模态表现**：
    - `Full-5` 模态（`n = 8,926`）：`M1+K1` 合成 `PQI` MAE 由 `M0a` 的 `0.8413` 降至 **`0.6585`**（`PCI` `1.4578 → 1.3781`，`RQI` `0.5771 → 0.5288`，`RDI` `0.7322 → 0.6917`，`SRI` `2.9339 → 2.4522`）；`M1+K1+K2` 在 `Full-5` 进一步将 `PCI` MAE 降至 `1.3627`、`RQI` 降至 `0.5246`、`SRI` 降至 `2.4497`。
    - `PCI-Fallback` 降级模态（外侧缺项车道 `n = 2,780`）：`M1+K1` 将 `PCI` MAE 由 `M0a` 的 `2.7386`、`M1-Base` 的 `2.350` 显著降至 **`2.114`**，说明外侧车道缺失多传感器指标时，`K1` 病害/结构/荷载知识补偿效应尤为突出。
  - **1 km 空间块配对 Bootstrap（`452` 块，`2,000` 次重采样，种子 `42`）**：统一 `PCI` 上 `M1+K1` 相对 `M1-Base` 的 MAE 下降量为 **`+0.1335`（95% CI `[+0.0986, +0.1689]`）**、MSE 下降 **`+0.4401`（95% CI `[+0.1900, +0.6685]`）**，统计显著；在浅层树模型上直接平铺叠加 `K2` 相对 `M1+K1` 的整体 MAE 变化为 `−0.0110`（95% CI `[−0.0290, +0.0064]`，跨零），主要改善 `Full-5` 主车道局部连续指标而在外侧降级车道略增方差，为下一阶段 `Pred-S2` 引入结构门控时空图神经网络提供了明确的对比动机。

### 测试与隔离审计

- `pytest -W error::FutureWarning tests/prediction tests/test_baseline_preservation.py`：**29 项全部通过**，无警告；`git diff --check` 无格式问题。
- 只读核验 `freeze.json`（135 项）、`stage2_manifest.json`（25 项）与 `assessment_code_manifest.json`（12 项）全部 `drift=[]`，`uv.lock` 与既有知识层受保护结果目录零改动。
- **阻塞事项与下一阶段依赖**：无阻塞；`2024→2025` 测试集保持封存。待用户授权后启动 **`Pred-S2`**（基于 Apple Silicon MPS 实现 `M2` 时序基线与 `M3` 知识引导结构门控时空多任务网络 `KG-STMTN`，接入 `K3` `JTG 5210-2018` 合成耦合/非对称软单调损失与 `K4` 掩码双模态共享训练）。

## 2026-12-07 性能预测层 Pred-S2（Apple Silicon MPS 时空神经模型与 K3/K4 消融验证）

在保持 `uv.lock` 及三份冻结清单字节不变的前提下，为 `.venv` 安装 `PyTorch 2.15.0`（`mps:0` 启用确定性算法，MPS 分类嵌入采用等价独热矩阵查表消除原子梯度顺序波动），实现纯时序基线 `M2-MaskedGRU`、知识引导结构门控时空多任务网络 `M3-KG-STMTN`、受控消融变体 `M3-NoK3-NoK4` / `M3-NoK3` 及树—神经融合模型 `M3+M1-Hybrid`，并依据 `review-astra` 跨模型只读审查完成三项因果隔离强化与字节级封存核验。

### 实际命令

```sh
.venv/bin/python scripts/prediction/run_pred_s2_validation.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-final-s2-pytest
git -c core.whitespace=cr-at-eol diff --check
```

### 主要产物与统计

- **核心实现与因果隔离机制（[kg_stmtn.py](../src/pavement_knowledge/prediction/models/kg_stmtn.py) · [hybrid_ensemble.py](../src/pavement_knowledge/prediction/models/hybrid_ensemble.py) · [pred_s2_neural_v1.yaml](../configs/prediction/pred_s2_neural_v1.yaml)）**：
  - 所有神经模型在训练折内部按 `1 km` 空间块留出 `15%` 选择最佳轮数，再在完整训练折重训；内层选轮时 `K2` 历史案例先验仅以内层拟合块重算（引用到拟合池外的案例数为 `0`）。
  - `K3` 非对称软单调衰减正则与容忍度 $\tau_k$（自然训练过渡正部变化的 90% 分位数，下限 `0.25` 分）仅使用基准年 $\le t$ 可见的车道养护、方向级候选及养护冲突标志构造掩码，完全不读取 `eval_only_*` 回顾性字段。
  - `M3+M1-Hybrid` 在 `2022→2023` 校准折内将空间块平分为互斥的两组：**`227` 个块（`5,730` 行）**用于拟合模式×指标凸组合权重，另外 **`227` 个块（`6,012` 行）**用于 Split Conformal 区间校准（块交集为 `0`）。
  - 全流程仅解码 `train` 与 `val` 行组并校验内容摘要，封存 `test`（`2024→2025`）仅检查 Parquet 尾部页脚元数据，字节偏移监控测试确认封存压缩页读取字节数为 **`0`**（`frozen_test_touched: false`）。
- **2023→2024 验证集对比与 K3/K4 消融结果（[pred_s2_report.md](../results/research/performance_prediction/pred_s2_neural/pred_s2_report.md) · [val_model_comparison.csv](../results/research/performance_prediction/pred_s2_neural/val_model_comparison.csv) · [val_k3_k4_ablation_bootstrap.csv](../results/research/performance_prediction/pred_s2_neural/val_k3_k4_ablation_bootstrap.csv) · [val_predictions.parquet](../results/research/performance_prediction/pred_s2_neural/val_predictions.parquet)）**：
  - 共归档 7 个对比模型 × `11,706` 行 = **`81,942` 条逐行验证预测**。
  - **K4（掩码感知双模态共享主干：`M3-NoK3` vs `M3-NoK3-NoK4`）**：1 km 空间块配对 Bootstrap（`2,000` 次重采样）证实，`K4` 共享表征将外侧缺项车道 `PCI-Fallback`（`n = 2,780`，`103` 块）的 MAE 从 `2.8042` 大幅降至 **`2.4106`（下降 `+0.3936`，95% CI `[+0.2836, +0.5116]`）**，将 `Full-5` 合成 `PQI` MAE 从 `0.8206` 降至 **`0.7872`（下降 `+0.0334`，95% CI `[+0.0190, +0.0472]`）**，统一 `PCI` MAE 从 `1.7446` 降至 **`1.6730`（下降 `+0.0716`，95% CI `[+0.0381, +0.1034]`）**，并将共形 80% 区间覆盖率从 `64.45%` 恢复至精确名义水平 **`80.06%`**（宽度 `4.8110`）。
  - **K3（`JTG 5210-2018` 合成耦合与非对称软单调物理约束：`M3-KG-STMTN` vs `M3-NoK3`）**：将 `Full-5` 合成 `PQI` MAE 进一步从 `0.7872` 降至 **`0.7611`（下降 `+0.0261`，95% CI `[+0.0154, +0.0359]`）**，`SRI` MAE 从 `3.1645` 降至 `2.8550`；在自然演变子集（`n = 10,769`）上，将统一 `PCI` 的反物理大幅跳升率（`>2` 分）从 **`6.25%` 压降至 `2.73%`**（降幅逾 56%，显著低于 `M1+K1` 的 `8.17%` 与 `M2-MaskedGRU` 的 `8.44%`），`Full-5 PQI >2` 分跳升率从 `1.00%` 降至 `0.12%`；代价是抑制正向跳变使含未记录小修样本的统一 `PCI` 点预测 MAE 上升 `0.0475`（`1.6730 → 1.7204`）。
  - **树模型、神经模型与融合模型综合对照**：结构化面板上树模型 `M1+K1`（CatBoost + 多源本体知识）整体点预测精度仍最优（统一 `PCI` MAE **`1.5530`**、`PCI-Fallback` **`2.1145`**、`Full-5 PQI` **`0.6585`**）；纯时序 `M2-MaskedGRU` 在高持续性平滑指标 `Full-5 RQI`（**`0.5119`**）和 `PBI`（`0.0419`）上表现突出；`M3+M1-Hybrid` 显著优于纯神经 `M3-KG-STMTN`（统一 `PCI` MAE `1.6240` vs `1.7204`，`ΔMAE = +0.0965`，95% CI `[+0.0743, +0.1208]`），并在 `Full-5 RQI`（`0.5141`）、`SRI`（`2.4514`）和 `PBI`（`0.0499`）上优于单树模型 `M1+K1`（`0.5288 / 2.4522 / 0.0545`），同时兼具更低的自然演变反物理跳升率（`5.23%` vs `8.17%`）与更窄的校准区间（`5.0571` vs `5.1415`，`PICP = 84.81%`）。

### 测试与隔离审计

- `pytest -W error::FutureWarning tests/prediction tests/test_baseline_preservation.py`：**48 项全部通过**，无警告；`git diff --check` 无格式问题。
- 只读核验 `freeze.json`（135 项）、`stage2_manifest.json`（25 项）、`assessment_code_manifest.json`（12 项）与 `Pred-S1` 验证清单全部 `drift=[]`。
- **阻塞事项与下一阶段依赖**：无阻塞；`2024→2025` 测试集仍完好封存。待用户授权后启动 **`Pred-S3`**（正式解封 `2024→2025` 测试集，使用锁定超参与验证折校准进行一次性对比、滚动起点稳定性检验、7 路段留一跨路泛化 LORO、尾部退化与特征归因分析及论文图表产出）。

## 2026-12-07 性能预测层 Pred-S3（2024→2025 封存测试集一次性锁定评测、时空稳健性与论文图表产出）

获用户授权后解封 `2024→2025` 冻结测试集（`11,706` 条跃迁、`452` 个 1 km 空间块，其中 `Full-5` 完整五项可评 `8,925` 条、`PCI-Fallback` 外侧降级车道 `2,780` 条、输入齐备但目标年缺分项 `1` 条、自然演变子集 `10,724` 条），严格沿用 `Pred-S1` / `Pred-S2` 锁定配置在不做任何测试反馈调参的前提下完成一次性盲测比较、3 个滚动起点稳定性检验、7 路段留一跨路零样本泛化（LORO）、共形区间校准曲线、子组/特征归因/轨迹诊断及 5 幅 600 DPI 论文级高清图表（PNG/PDF/SVG）产出，并通过 `review-astra` 跨模型只读审查五项强化后完整复跑核验。

### 实际命令

```sh
.venv/bin/python scripts/prediction/run_pred_s3_evaluation.py
.venv/bin/python scripts/prediction/generate_prediction_figures.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-final-s3-pytest
git -c core.whitespace=cr-at-eol diff --check
```

### 主要产物与统计

- **核心脚本与配置（[pred_s3_test_v1.yaml](../configs/prediction/pred_s3_test_v1.yaml) · [run_pred_s3_evaluation.py](../scripts/prediction/run_pred_s3_evaluation.py) · [pred_s3_analysis.py](../scripts/prediction/pred_s3_analysis.py) · [pred_s3_report.py](../scripts/prediction/pred_s3_report.py) · [generate_prediction_figures.py](../scripts/prediction/generate_prediction_figures.py)）**：
  - 点模型使用 `2020–2023` 基准年 `41,784` 条跃迁（最晚标签 `2024` 年），分位数模型与 `Hybrid` 凸组合子模型使用 `2020–2022` 基准年 `30,078` 条跃迁（最晚标签 `2023` 年）；单模型共形区间在 `2023→2024`（`11,706` 条）上校准，`M3+M1-Hybrid` 按锁定种子 `42` 将 `2023→2024` 的 `452` 个空间块互斥对半切分为 `226` 块（`5,678` 条，权重拟合）与 `226` 块（`6,028` 条，共形校准）。所有主模型、滚动折与 7 个 LORO 折均在读取 `test` 行组前完成拟合与校准（`test_rows_loaded_after_all_fitting: true`）。
  - 依 `review-astra` 审查强化：① 默认拟合守卫 `require_fit_rows` 强制要求可核验 `split` 与年份上限（拒绝剥离 `split` 或跨入 `2024→2025` 的数据）；② 拟合前强制校验 `M3+M1-Hybrid` 组件配方、网格与收缩参数与 `Pred-S2` 封存清单一致；③ 多水平校准曲线显式记录相邻名义覆盖率非嵌套计数与比率（`non_nested_prev_count` / `non_nested_prev_rate`），保持锁定 80% 区间逐行精确一致；④ LORO 汇总 `n_routes` 严格统计各模式/指标实际贡献路线数（如 `pci_fallback` 为 `3` 条外侧多车道高速）；⑤ 结构边界子组三分互斥穷尽划分为 `boundary`（`2,914` 条）、`confirmed_interior`（`8,754` 条）与无法判定纵向连续性的 `unassessable`（`38` 条非标准长度单元）。
- **2024→2025 一次性锁定测试核心结果（[pred_s3_report.md](../results/research/performance_prediction/pred_s3_locked_test/pred_s3_report.md) · [test_model_comparison.csv](../results/research/performance_prediction/pred_s3_locked_test/test_model_comparison.csv) · [test_paired_bootstrap.csv](../results/research/performance_prediction/pred_s3_locked_test/test_paired_bootstrap.csv) · [test_predictions.parquet](../results/research/performance_prediction/pred_s3_locked_test/test_predictions.parquet)）**：
  - 共归档 11 个模型 × `11,706` 行 = **`128,766` 条逐行盲测预测**（全部标记 `knowledge_kind = "model_prediction"`，`Full-5` 行逐行满足 `JTG 5210—2018` `PQI` 确定性合成）。
  - **统一 `PCI_standard`（`n = 11,706`）**：**`M3-KG-STMTN` 取得全场最低 MAE = `1.6590`**（RMSE `2.6758`，$R^2 = 0.5394$，最低偏差 `Bias = +0.1461`），优于 `M3-NoK3`（`1.6840`）、`M0a-Persistence`（`1.6906`）、`M3-NoK3-NoK4`（`1.7058`）、`M3+M1-Hybrid`（`1.7140`，取得全场最低 **RMSE = `2.6636`**、最高 **$R^2 = 0.5436$** 与最高 **MSE Skill = `0.2869`**）、`M2-MaskedGRU`（`1.7270`）、`M1+K1`（`1.7328`）与 `M1-Base`（`1.8668`）。`M3-KG-STMTN` 相对 `M1+K1` 的 1 km 空间块配对 Bootstrap `ΔMAE = +0.0737 [+0.0509, +0.0957]`。
  - **`Full-5` 完整五项与合成 `PQI`（`n = 8,925`）**：**`M3+M1-Hybrid` 取得全场最低合成 `PQI` MAE = `0.6527`（95% CI `[0.6196, 0.6869]`）**，显著优于 `M1+K1`（`0.6614`，`ΔMAE = +0.0086 [+0.0054, +0.0117]`）、`M3-KG-STMTN`（`0.6673`，`ΔMAE = +0.0146 [+0.0066, +0.0227]`）、`M1-Base`（`0.7116`）与 `M0a-Persistence`（`0.7247`）；分项上 `M3+M1-Hybrid` 同时取得最低 `RQI` MAE（**`0.4785`**）与最低 `SRI` MAE（**`2.6101`**），`M1+K1` 取得最低 `RDI` MAE（**`0.7225`**），近恒定高持续性分项 `PCI(Full-5)`（`1.2992`）与 `PBI`（`0.0812`）由 `M0a-Persistence` 占优。
  - **`PCI-Fallback` 外侧缺项车道（`n = 2,780`）**：**`M3-KG-STMTN` 取得全场最低 MAE = `2.4801`**，大幅优于 `M3-NoK3`（`2.5936`）、`M3-NoK3-NoK4`（`2.6339`）、`M1+K1`（`2.7196`，`ΔMAE = +0.2396 [+0.1912, +0.2859]`）、`M2-MaskedGRU`（`2.9311`）、`M0a-Persistence`（`2.9480`）和 `M1-Base`（`3.1086`）。
  - **四类知识机制盲测消融（`2,000` 次 1 km 空间块配对 Bootstrap）**：
    - `K1`（`M1+K1` vs `M1-Base`）：统一 `PCI` `ΔMAE = +0.1340 [+0.1024, +0.1669]`、`Full-5 PQI` `+0.0502 [+0.0397, +0.0621]`、`PCI-Fallback` **`+0.3890 [+0.3158, +0.4610]`**；
    - `K2`（树上平铺 `M1+K1+K2` vs `M1+K1`）：统一 `PCI` `−0.0051 [−0.0175, +0.0067]`（跨零），而接入结构门控深度主干（`M3-NoK3-NoK4` vs `M2-MaskedGRU`）在 `Full-5 PQI`（`+0.0442 [+0.0235, +0.0685]`）和 `PCI-Fallback`（`+0.2972 [+0.2368, +0.3526]`）显著获益；
    - `K4`（`M3-NoK3` vs `M3-NoK3-NoK4`）：统一 `PCI` `+0.0218 [+0.0002, +0.0437]`、`PCI-Fallback` `+0.0403 [+0.0006, +0.0827]`；
    - `K3`（`M3-KG-STMTN` vs `M3-NoK3`）：统一 `PCI` **`+0.0250 [+0.0098, +0.0405]`**、`PCI-Fallback` **`+0.1136 [+0.0779, +0.1495]`**，并将自然演变组（`n = 10,724`）反物理正向跳升 `>2` 分比例压降至全场最低 **`2.46%`**（对比 `M3-NoK3` `3.54%`、`M1+K1` `4.63%`、`M2-MaskedGRU` `6.31%`、`M0c-RidgeAR` `10.49%`）；自然演变高风险退化尾部（`n = 3,072`）上 `M1+K1`（MAE `3.5998`，Skill `22.82%`）与 `M3+M1-Hybrid`（MAE `3.6318`，Skill `22.14%`）显著优于 `M0a-Persistence`（`4.6643`）。
- **时空稳健性、共形校准与论文图表（[rolling_origin_stability.csv](../results/research/performance_prediction/pred_s3_locked_test/rolling_origin_stability.csv) · [loro_route_generalization.csv](../results/research/performance_prediction/pred_s3_locked_test/loro_route_generalization.csv) · [loro_fold_audit.parquet](../results/research/performance_prediction/pred_s3_locked_test/loro_fold_audit.parquet) · [test_interval_calibration.csv](../results/research/performance_prediction/pred_s3_locked_test/test_interval_calibration.csv) · [test_subgroup_robustness.csv](../results/research/performance_prediction/pred_s3_locked_test/test_subgroup_robustness.csv) · [test_feature_attribution.csv](../results/research/performance_prediction/pred_s3_locked_test/test_feature_attribution.csv) · [figures/](../results/research/performance_prediction/pred_s3_locked_test/figures/)）**：
  - **3 个滚动起点（`2022→2023`、`2023→2024`、`2024→2025`）**：随训练历史由 2 年扩至 4 年，`M3-KG-STMTN` 统一 `PCI` MAE 随数据积累单调下降（`1.8839 → 1.7204 → 1.6590`），`M1+K1` 在三个窗口稳定优于 `M1-Base`（`1.9099 / 1.5530 / 1.7328` vs `2.1336 / 1.6864 / 1.8668`）。
  - **7 路段留一跨路泛化（LORO）**：在未见过目标路线的零样本条件下，`M1+K1` 相对 `M1-Base` 仍显著降低跨路误差（`ΔMAE = +0.0653 [+0.0359, +0.0948]`），且在老旧高退化路线（云罗 `G2518` `2.4030 → 2.3022`、云罗 `S51` `2.6414 → 2.3823`）上 `M3-KG-STMTN` 与 `M1+K1` 均优于持续性基线；但在新开通近似恒定满分的路线（新博 `G0422` `0.3297`、新阳东 `S14` `0.4386`）上跨路学习存在基线漂移，使全网微平均由 `M0a-Persistence` 领先（`1.6906` vs `M1+K1` `1.9377`、`M3+M1-Hybrid` `1.9895`），客观界定了跨路零样本迁移需结合路线服役阶段先验的适用边界。
  - **80% 共形预测区间校准**：Split Conformal 将 `M1+K1` 统一 `PCI` 覆盖率由原始 `58.94%` 提升至 **`80.67%`**（宽度 `4.8050`，Winkler `8.5187`），`M3-NoK3` 达 **`80.93%`**，`M3+M1-Hybrid` 达 `77.99%` 并取得主模型最优 **Winkler = `8.2415`**（`Full-5 PQI` `PICP = 88.03%`，宽度仅 `2.6631` 分）。
  - **论文级高清图表**：导出 `fig1`—`fig5` 共 **15 个图件文件**（`600 DPI` PNG + 矢量 PDF/SVG，中文字体 `PingFang HK` 零缺字警告、零文字裁切与零标注碰撞）。

### 测试与隔离审计

- `pytest -W error::FutureWarning tests/prediction tests/test_baseline_preservation.py`：**83 项全部通过**，无警告；`git diff --check` 无格式问题。
- 只读核验 `freeze.json`（135 项）、`stage2_manifest.json`（25 项）、`assessment_code_manifest.json`（12 项）、`panel_manifest_v1.json`（3 项）、`pred_s1_validation/manifest.json`（6 项）、`pred_s2_neural/manifest.json`（6 项）及 `pred_s3_locked_test/manifest.json`（输入 42 项、输出 27 项）全部 `drift=[]`。
- **阻塞事项与下一阶段依赖**：无阻塞。待用户审阅确认并授权后启动最终批次 **`Pred-S4`**（可追溯预测推理服务封装、前瞻性适用规则联动预览与硕士论文实验章节材料总装交付，实施时严格保持 `freeze.json` 中既有 API 文件零漂移）。

## 2026-12-07 性能预测层 Pred-S4（可追溯预测服务、前瞻规则预筛、Demo 工作区与论文实验总装交付）

获用户授权后完成路面性能预测层最终批次 **`Pred-S4`**。在不改动 `freeze.json`、`stage2_manifest.json`、`assessment_code_manifest.json` 及 `Pred-S0`—`Pred-S3` 全部 7 份封存清单内任何受保护文件的前提下，采用增量扩展模式完成跨期运行时模型包与 `2025` 运营预测快照构建、只读可追溯预测与前瞻规范适用性预筛服务、统一 FastAPI 入口、Demo 前端「性能预测」工作区及硕士论文实验章节材料包总装，并通过 `review-astra` 跨模型只读审查八项强化后完整重打包与全套集成测试验收。

### 实际命令

```sh
.venv/bin/python scripts/prediction/package_pred_s4_delivery.py
.venv/bin/python -m pytest -W error::FutureWarning -q tests/prediction tests/test_knowledge_api.py tests/test_baseline_preservation.py --basetemp=/private/tmp/roadkg-final-s4-reviewer
git -c core.whitespace=cr-at-eol diff --check
```

### 主要产物与统计

- **运行时推理模型与因果快照（[pred_s4_delivery_v1.yaml](../configs/prediction/pred_s4_delivery_v1.yaml) · [package_pred_s4_delivery.py](../scripts/prediction/package_pred_s4_delivery.py) · [manifest.json](../results/research/performance_prediction/pred_s4_delivery/manifest.json)）**：
  - **两套跨期隔离 CPU 推理制品**：`runtime_models_2023.pkl`（由 `2020–2022` 拟合，`latest_observed_year_ = 2023`，专供 `as_of_year = 2023` 无泄漏回测）与 `runtime_models_2024.pkl`（由 `2020–2023` 拟合、`226/226` 互斥空间块校准，`latest_observed_year_ = 2024`，供 `2024→2025` 与 `2025→2026` 推理）。在 Apple Silicon `mps:0` 确定性训练后转存 CPU 权重；4 个支持模型（`M3+M1-Hybrid`、`M3-KG-STMTN`、`M1+K1`、`M0a-Persistence`）在验证窗与锁定测试窗各逐行核验 `11,706` 条，点值与共形区间端点的序列化最大绝对误差分别仅为 **`4.77e-6`** 与 **`6.68e-6`**（远低于 `1e-5` 容差）。
  - **2025 运营前瞻快照与历史补齐快照**：从只读 `pavement_knowledge.duckdb` 构建 [operational_2025_features.parquet](../results/research/performance_prediction/pred_s4_delivery/operational_2025_features.parquet)（覆盖 7 条高速 **`14,744` 个** 2025 年合格百米单元，其中 `Full-5` `8,925` 个、`PCI-Fallback` `5,819` 个，`K2` 跨路/跨空间块因果先验违规数为 `0`）、[unscored_historical_base_features.parquet](../results/research/performance_prediction/pred_s4_delivery/unscored_historical_base_features.parquet)（补齐 2023 年有合格基准检测但次年未测的 `36` 个单元，使历史可预测资格完全独立于次年检测可用性）及 [segment_trajectories_2020_2025.parquet](../results/research/performance_prediction/pred_s4_delivery/segment_trajectories_2020_2025.parquet)（`68,270` 条年度实测记录，热查询 `P95 < 5 ms`）。
- **可追溯预测 API、前瞻规则预筛与 Demo 前端（[service.py](../src/pavement_knowledge/prediction/service.py) · [api.py](../src/pavement_knowledge/prediction/api.py) · [knowledge_service.py](../scripts/knowledge_service.py) · [index.html](../app/index.html) · [dashboard.js](../app/dashboard.js) · [prediction_view.js](../app/prediction_view.js) · [api_documentation.md](api_documentation.md)）**：
  - `create_unified_app(root)` 无侵入挂载 `GET /api/v1/prediction_catalog`、`POST /api/v1/predict_performance` 与经 SHA-256 字节校验的 `/prediction/figures/{name}`，完整保留原有全部 19 项知识操作路由与只读 DuckDB 约束。
  - 支持 `Full-5`（五分项预测 + `JTG 5210—2018` 确定性合成 `PQI`）与 `PCI-Fallback`（缺测任一辅助分项时自动降级单指标预测，`pqi_forecast = null`），并支持 `force_mode: "pci_fallback"` 或 `overrides` 指标覆盖情景推演（实时重算历史滚动极值/标准差、年度差分、空间残差及 `K2` 相似案例先验）。
  - 所有预测输出与前瞻规范规则预筛卡均严格标记 `knowledge_kind = "model_prediction"`、`not_measured_fact = true`；规则预筛复用已审核 P4 三值规则引擎并校验底层数据库与规则文件哈希，完整保留缺现场参数时的 `insufficient_information`、条款定位符与跨规范版本冲突提示（`CONF_001` / `CONF_002`）。
  - 依 `review-astra` 审查完成八项加固：① 回顾性查询传入早于 `as_of_year` 的 `as_of_date` 返回 `HTTP 422`，传入有效 `as_of_date` 时自动隐藏晚于该日期的目标年实测对照；② 形如 `segment_id` 的文本未命中时直接返回 `no_data`，绝不误扩展为整条路线预测；③ 历史预测资格与次年评分面板解耦（补齐 2023 年 `36` 个缺次年观测路段）；④ 规则预筛前强制校验有效 DuckDB、规范、分类与规则 Schema 哈希；⑤ 基准摘要表与 `/prediction/figures/` 图件均经 SHA-256 字节校验后提供；⑥ 残缺或篡改交付清单统一返回 `HTTP 503 unavailable`；⑦ 稳健性总表保留原始 `source` 列（`refit` / `pred_s1_s2` / `locked_test`）并新增 `source_file`；⑧ 图 5 特征归因清单采用封存源表精确分母 `11,705`（`Full-5` `8,925` + `PCI-Fallback` `2,780`）。
- **硕士论文性能预测章节实验总装包（[thesis_prediction_chapter_pack.md](../results/research/performance_prediction/pred_s4_delivery/thesis_prediction_chapter_pack.md) · [thesis_table_main_dual_mode.md](../results/research/performance_prediction/pred_s4_delivery/thesis_table_main_dual_mode.md) · [thesis_table_knowledge_ablation.md](../results/research/performance_prediction/pred_s4_delivery/thesis_table_knowledge_ablation.md) · [thesis_table_spatiotemporal_robustness.md](../results/research/performance_prediction/pred_s4_delivery/thesis_table_spatiotemporal_robustness.md) · [thesis_figure_manifest.csv](../results/research/performance_prediction/pred_s4_delivery/thesis_figure_manifest.csv) · [sample_prediction_traces.json](../results/research/performance_prediction/pred_s4_delivery/sample_prediction_traces.json)）**：
  - 汇总 `Pred-S0`—`Pred-S4` 问题定义、零泄漏协议、双模式主对比表（CSV/MD）、`K1–K4` 双时间窗配对 Bootstrap 消融表（CSV/MD）、滚动起点与七路 LORO 稳健性表（CSV/MD）、15 份高清图件中文图注与分母索引表及 6 类真实接口调用溯源实录。

### 测试与隔离审计

- `pytest -W error::FutureWarning tests/prediction tests/test_knowledge_api.py tests/test_baseline_preservation.py`：**136 项全部通过**（`Pred-S0`—`Pred-S4` 专项测试 + 原有知识 API 与基线保护测试），`git diff --check` 与前端 ES Module 语法检查均无问题。
- 只读核验全部 **7 份既有封存清单**（`freeze.json` 135 项、`stage2_manifest.json` 25 项、`assessment_code_manifest.json` 12 项、`panel_manifest_v1.json` 3 项、`pred_s1_validation/manifest.json` 6 项、`pred_s2_neural/manifest.json` 6 项、`pred_s3_locked_test/manifest.json` 69 项）及 `pred_s4_delivery/manifest.json`（输入 242 项、输出 14 项）全部 `drift=[]`；`databases/pavement_knowledge.duckdb` 与 `uv.lock` 哈希前后完全一致。
- **阶段结论**：授权的路面性能预测层（**`Pred-S0`—`Pred-S4`**）已全部按计划完成并交付验收，无遗留阻塞事项。
