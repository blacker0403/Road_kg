# 规范知识图谱

独立图谱以规范版本、章节、条款、表格、公式和条文说明组织原文，通过同一快照 ID 和条款 ID 将 Neo4j 图谱与嵌入式 Qdrant 检索结果对应起来。正文和条文说明有独立标签。术语、指标、病害、工法及既有审核规则使用独立节点，指标和工法复用项目本体 ID。

## 在 Demo 中浏览

从侧栏「规范知识图谱」进入，或打开[当前规范快照](http://127.0.0.1:8000/#standard-graph)。选择规范版本后搜索条款，可从检索结果切换到对应节点。点击关系图中的节点可查看原文或切换中心。原文抽屉保留表格、表注和证据位置。勾选「显示待复核候选」后，虚线标出模型候选，关系证据中显示模型和相似度。

## 构建和检索

在项目根目录执行。模型目录与 Python 环境沿用当前 .env 中的 PK_EMBEDDING_PATH 和 PK_EMBEDDING_PYTHON，文件配置见 [standard_graph.yaml](../configs/standard_graph.yaml)。发布需要支持多数据库的本地 Neo4j 和有建库权限的用户。

    .venv/bin/python scripts/build/build_standard_graph.py build
    .venv/bin/python scripts/build/build_standard_graph.py publish <快照目录>
    .venv/bin/python scripts/build/build_standard_graph.py search <快照目录> "水泥混凝土路面 RQI 等级划分" --standard "JTG 5210-2018"

构建命令打印快照目录。目录包含 nodes.jsonl、edges.jsonl、evidence.jsonl、quarantine.jsonl、manifest.json 和 Qdrant 本地数据。边的证据记录包含来源哈希、行号和原文片段，抽查过的条款额外带 PDF 页码。Neo4j 边属性 evidence_json 保留完整证据。新稿整本校勘仍待完成，转写引用的扫描图片可通过归档 PDF 查验。当前快照和验收记录见[项目进度](progress.md)。

## 抽取与审核

- 章节层级、显式引用和术语定义取自原稿结构。仅给出编号族的跨规范引用保留为 StandardReference，可查看已有版本，供人工确认适用版本。
- BGE-M3 在本地编码术语、定义和条文文本。术语候选通过向量相似度和首选与次选差值筛选。条款已出现受控术语时，模型对关联的定义排序，优先在同一版本比较。同义归一与定义候选保留分数，均为 pending_review。
- JTG 5210—2018 新稿在快照中使用自己的哈希和来源 ID。被冻结的同名记录因正文属于 JTG 5211—2024，作为隔离记录保留。新稿的 review_status 为 pending_review。
- 图谱引用现有已审核规则和其原文证据。新关系未接入项目正式推理或历史回测。相似度是排序分数，关系准确率仍需独立人工标注验证。

## 在 Neo4j Browser 中浏览

选择 road-standards 数据库，再运行查询。NormativeCatalog 指向当前发布的快照，重新导入同一快照可重复执行。

    :use road-standards

JTG 5210—2018 的 PQI 分项及出处

    MATCH (catalog:NormativeCatalog {id:'normative'})
    MATCH p=(i:PerformanceIndicator {id:'IND_PQI'})-[r:HAS_SUB_INDICATOR]->(:PerformanceIndicator)
    WHERE i.snapshot_id=catalog.snapshot_id AND r.standard_code='JTG 5210-2018'
    RETURN p, r.evidence_locator, r.via_clause_id

JTG 5210—2018 的等级表及两条表注

    MATCH (catalog:NormativeCatalog {id:'normative'})
    MATCH p=(a:Article)-[:REFERENCES]->(t:Table)
    WHERE a.snapshot_id=catalog.snapshot_id AND a.standard_code='JTG 5210-2018'
      AND a.clause_number='4.0.2' AND t.clause_number='表4.0.2'
    RETURN p, t.pdf_page, t.table_footnotes, t.page_or_location

JTG 5142—2019 的微表处条款、表格与已审核规则

    MATCH (catalog:NormativeCatalog {id:'normative'})
    MATCH p=(a:Article)-[:REFERENCES]->(t:Table)-[:HAS_REVIEWED_RULE]->(r:ApplicabilityRule)
    WHERE a.snapshot_id=catalog.snapshot_id AND a.standard_code='JTG 5142-2019'
      AND a.clause_number='8.4.1' AND t.clause_number='表8.4.1'
    MATCH work=(r)-[:RULE_FOR_TREATMENT]->(:Treatment)
    MATCH indicator=(r)-[:RULE_USES_INDICATOR]->(:PerformanceIndicator)
    RETURN p, work, indicator

查询编码器待审核关系

    MATCH (catalog:NormativeCatalog {id:'normative'})
    MATCH p=(a:NormativeNode)-[r:CANDIDATE_ENTITY_LINK|CANDIDATE_TERM_DEFINITION]->(b:NormativeNode)
    WHERE a.snapshot_id=catalog.snapshot_id AND r.review_status='pending_review'
    RETURN p, r.score, r.evidence_locator
    ORDER BY r.score DESC, r.id
    LIMIT 20
