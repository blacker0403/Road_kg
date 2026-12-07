const figuresInfo = {
  "01_text_comparison": ["规范检索方法对比", "回顾性测试集", "比较 BM25、Dense 和 Hybrid 的 Precision、Recall、MRR 与 nDCG。"],
  "02_text_top_k": ["规范检索 Top-K 曲线", "回顾性测试集", "查看前 1、3、5、10 条结果的排序质量如何变化。"],
  "03_case_ablation": ["案例检索消融", "回顾性测试集", "逐项比较特征维度、等权、过滤与工程组去重设置。线段为按空间块重采样的 95% 区间。"],
  "04_coverage_sensitivity": ["案例信息覆盖敏感性", "开发集", "比较最低信息覆盖阈值和覆盖惩罚指数对 nDCG@10 的影响。"],
  "05_weight_sensitivity": ["案例单维权重敏感性", "开发集", "单独调整一个维度的权重，再与默认权重的排序表现比较。"],
  "06_rule_confusion": ["规则四态混淆矩阵", "回顾性测试集", "纵轴为独立核对状态，横轴为规则输出。对角线数字是正确判定的题数。"],
  "07_verified_subgraph": ["真实检测来源子图", "溯源实例", "展示从道路单元到 PQI 检测及原始 Excel 行的真实证据路径。"],
  "08_test_errors": ["回顾性错例分布", "回顾性测试集", "按事实不符、路径漏检、规则漏拦截等类型汇总失败与待核实问题。"],
  "09_fusion_evidence": ["多源证据融合对比", "回顾性测试集", "观察逐步加入图谱、案例和规则时，完整证据命中率如何变化。"],
  schema_paths: ["知识图谱 Schema", "P3 本体设计", "展示道路、检测、规范与历史案例的主要类型关系及查询路径。"],
};

const dimensions = {
  condition: "技术状况", distress: "病害", structure: "结构",
  traffic: "交通", history: "服役与养护史", semantic: "语义",
};

const methodsInfo = {
  R0_bm25: ["R0 · BM25 关键词", "用关键词的匹配程度排序规范条款。"],
  R1_dense: ["R1 · Dense 向量", "用 BGE-M3 文本向量比较问题和条款的语义相似性。"],
  R2_hybrid: ["R2 · Hybrid 混合检索", "用 RRF 合并 BM25 和向量排名。多源融合对比固定结构化事实通道，并以该规范检索作为起点。"],
  R3_plus_kg: ["R3 · 加图谱", "在 R2 的基础上返回知识图谱关系和证据路径。"],
  R4_plus_case: ["R4 · 加案例", "在 R2 的基础上加入相似工程案例。"],
  R5_plus_kg_case: ["R5 · 加图谱和案例", "在 R2 的基础上同时加入图谱路径和历史案例。"],
  R6_plus_rules: ["R6 · 加规则校核", "在 R5 的基础上校核适用条件并返回规则结论及依据。"],
  R6_rules: ["R6 · 规则四态校核", "单独评价适用、不适用、信息不足和冲突四种规则结论。"],
  P7_strict: ["P7 · 严格历史截面", "按截止日核查工程资料当时是否可获得。缺乏可用性证据时给出说明。"],
  C0_semantic: ["C0 · 仅语义", "排序只使用养护前结构、材料与病害文本向量。"],
  C1_condition: ["C1 · 仅技术状况", "排序只比较养护前的技术状况指标。"],
  C2_condition_distress: ["C2 · 加病害", "基于 C1，增加病害类型、严重度及实测量的比较。"],
  C3_plus_structure: ["C3 · 加结构", "基于 C2，增加路面类型、结构和材料的比较。"],
  C4_plus_traffic_history: ["C4 · 加交通与养护史", "基于 C3，增加交通、服役年限及养护史，共五个工程维度。"],
  C5_all: ["C5 · 默认六维", "在 C4 的五个工程维度上加入语义，使用默认权重与候选约束。"],
  equal_weights: ["六维等权", "六个维度采用相同的初始权重。"],
  no_compatibility_filter: ["取消工况兼容过滤", "保留路面类型或结构类别不兼容的候选，用来观察工况约束的作用。"],
  no_coverage_penalty: ["取消覆盖率惩罚", "保留最低覆盖阈值，排序分直接采用可比较部分的相似度。"],
  no_minimum_coverage: ["取消最低覆盖阈值", "允许低于原覆盖阈值的候选参与排序，继续按信息覆盖修正得分。"],
  no_quality_filter: ["取消质量分级过滤", "候选扩展到 A、B、C、D 级，用来衡量质量筛选的影响。"],
  no_group_deduplication: ["取消工程组去重", "同一工程组的多个子案例可同时返回，便于比较条目排名与工程组覆盖。"],
  "frozen_semantic_x0.50": ["冻结的语义降权方案", "将语义初始权重乘以 0.5，再归一化。配置在开发集选定，固定后用于测试集。"],
  ...Object.fromEntries(Object.entries(dimensions).map(([key, name]) =>
    ["without_" + key, ["移除" + name, "基于 C5 将该维度的权重置零，保留其他维度和候选约束。"]])),
};

const metricsInfo = {
  ndcg: ["排序质量 nDCG", "范围 0～1。结合相关性等级和排名位置，越靠前出现高相关证据，分数越高。@10 表示评价前十条。"],
  complete_task: ["完整证据命中率", "全部所需证据和状态均正确返回的问题比例。需要校核工法的题还要求规则四态判定正确。"],
  accuracy: ["规则准确率", "规则四态判对的题数占有效测试题数的比例。"],
  macro_f1: ["规则宏平均 F1", "对每种规则状态分别计算查准率与召回率的调和平均，再对各状态等权平均。"],
  edition_gate_correct: ["规范版本时间校核正确率", "按截止日核对指定版次的发布、生效和适用时间，统计正确放行或正确拦截的题目比例。"],
  abstained_and_explained: ["正确保留判断并说明的比例", "对缺乏历史可用性证据的情景，统计妥善保留判断并说明缺项的比例。"],
  engineering_records_returned: ["工程证据平均返回量", "严格历史工程题每题返回的工程证据条数。本组情景均缺可核实的资料可用时间，零条表示通过这组时间闸门检查。"],
  precision: ["查准率 Precision@K", "前 K 条中命中已标注相关项的数量除以 K。"],
  recall: ["召回率 Recall@K", "已标注相关项中，被前 K 条找回的比例。"],
  mrr: ["平均倒数排名 MRR@K", "每题取首条相关结果名次的倒数，前 K 条均未命中时记为零，再求均值。"],
  group_recall: ["工程组召回率", "在已标注相关的工程组中，前 K 条案例覆盖到的工程组比例。"],
  evidence_coverage: ["平均证据覆盖率", "每题命中的证据要求数占该题全部要求数的比例，再对有效题求平均。"],
};

const taskNames = {
  text: "规范检索", fusion: "多源证据融合", case: "案例检索",
  sensitivity_test: "案例权重验证", rule: "规则校核", availability: "工程历史可用性",
};
const scopeNames = {annual_status: "历年检测", case: "历史案例"};

function researchLink(create, href, text, label) {
  const link = create("a", {text});
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener";
  link.setAttribute("aria-label", label);
  return link;
}

function renderGallery(figures, create) {
  const grid = create("div", {className: "research-gallery"});
  for (const item of figures) {
    const {id, formats} = item;
    const [title, scope, note] = item.title ? [item.title, item.scope, item.caption] :
      figuresInfo[id] ?? [id, "科研图表", ""];
    const figure = create("figure", {className: "research-figure"});
    const preview = formats.png ?? formats.svg;
    if (preview) {
      const imageLink = researchLink(create, formats.svg ?? preview, undefined, "查看" + title + "原图");
      imageLink.className = "research-preview";
      const image = create("img");
      image.src = preview;
      image.alt = title;
      image.loading = "lazy";
      imageLink.append(image);
      figure.append(imageLink);
    }
    const caption = create("figcaption");
    caption.append(create("p", {className: "small", text: scope}), create("h3", {text: title}));
    if (note) caption.append(create("p", {className: "small", text: note}));
    const formatsList = create("div", {className: "research-formats"});
    for (const [format, href] of Object.entries(formats)) {
      const type = format.toUpperCase();
      formatsList.append(researchLink(create, href, type, title + " " + type));
    }
    caption.append(formatsList);
    figure.append(caption);
    grid.append(figure);
  }
  return grid;
}

function glossary(title, keys, definitions, create) {
  const panel = create("details", {className: "experiment-guide"});
  panel.append(create("summary", {text: title}));
  const list = create("dl");
  for (const key of new Set(keys)) {
    if (!definitions[key]) continue;
    const [name, meaning] = definitions[key];
    const item = create("div");
    const term = create("dt", {text: name});
    term.append(create("code", {text: key}));
    item.append(term, create("dd", {text: meaning}));
    list.append(item);
  }
  panel.append(list);
  return panel;
}

function p8Statistics(rows, {create, table, fixed, labeledId}) {
  const panel = create("details", {className: "research-data"});
  panel.append(create("summary", {text: "P8 冻结测试统计 · " + rows.length + " 项"}), table(rows, [
    ["评价任务", (r) => [taskNames[r.task] ?? r.task, scopeNames[r.scope]].filter(Boolean).join(" · ")],
    ["时间口径", (r) => ({strict_as_of: "严格历史截面", retrospective: "回顾性"})[r.knowledge_time_mode] ?? r.knowledge_time_mode],
    ["方法", (r) => labeledId(methodsInfo[r.method]?.[0] ?? r.method, r.method)],
    ["指标", (r) => {
      const name = r.metric === "ndcg" && r.k ? "nDCG@" + r.k : metricsInfo[r.metric]?.[0] ?? r.metric;
      return labeledId(name, r.metric);
    }],
    ["均值", (r) => fixed(r.mean, 3) + (r.metric === "engineering_records_returned" ? " 条" : "")],
    ["有效／总题数", (r) => r.n + "／" + r.questions],
  ]));
  return panel;
}

const valueLabels = {
  raw_source_verified: "原表核验", supported: "现有证据支持", exploratory: "探索结果",
  not_supported: "未达到预注册目标", blocked: "待补证据", unit_subcase: "百米子案例",
  parent_corridor_case: "区间父案例", historical_state: "跨年度观测", missing_conflict: "PSSI 原表空白",
  single_fact: "单项事实", single_clause: "单条款", compositional: "组合条款",
  verified_true: "已核实为真", verified_false: "已核实为假", unknown: "未知", conflict: "冲突",
  derived: "已派生", candidate: "可能成立", not_applicable: "不适用",
  expected_outcome_rate: "符合预期比例", critical_missing_recall: "关键缺项召回率", conflict_f1: "冲突 F1",
};

function displayCell(value) {
  if (Object.hasOwn(valueLabels, value)) return valueLabels[value];
  if (/^-?\d+\.\d+(e[+-]?\d+)?$/i.test(value) && value.length > 7) {
    return Number(value).toFixed(3);
  }
  return value;
}

function renderResearchTopic(topic, index, baseline, helpers) {
  const {create, table} = helpers;
  const panel = create("section", {className: "research-topic surface"});
  panel.id = "research-" + topic.id;
  const head = create("header", {className: "research-topic-heading"});
  const title = create("h2", {text: topic.title});
  title.id = panel.id + "-title";
  panel.setAttribute("aria-labelledby", title.id);
  head.append(
    create("span", {className: "topic-index", text: "TOPIC " + String(index + 1).padStart(2, "0")}),
    title,
    create("p", {text: topic.intro})
  );
  panel.append(head);

  if (topic.findings?.length) {
    const facts = create("dl", {className: "research-findings"});
    for (const [scope, result, note] of topic.findings) {
      const finding = create("div");
      const detail = create("dd");
      detail.append(create("strong", {text: result}), create("p", {text: note}));
      finding.append(create("dt", {text: scope}), detail);
      facts.append(finding);
    }
    panel.append(facts);
  }

  if (topic.examples?.length) {
    const cases = create("div", {className: "research-examples"});
    for (const [title, note] of topic.examples) {
      const example = create("article");
      example.append(create("h3", {text: title}), create("p", {text: note}));
      cases.append(example);
    }
    panel.append(cases);
  }

  if (topic.figures.length) panel.append(renderGallery(topic.figures, create));

  const statistics = create("div", {className: "research-statistics"});
  const p8 = baseline.filter(row => topic.p8_tasks?.includes(row.task));
  if (p8.length) statistics.append(p8Statistics(p8, helpers));
  for (const result of topic.tables) {
    const details = create("details", {className: "research-data"});
    const caption = result.title + " · " + result.rows.length + " 行";
    const grid = table(result.rows, result.columns.map(([key, label]) => [label, row => displayCell(row[key])]));
    details.append(create("summary", {text: caption}), grid,
      researchLink(create, result.source, "打开完整 CSV", result.title + "源数据"));
    statistics.append(details);
  }
  if (statistics.childElementCount) panel.append(statistics);

  if (topic.links.length) {
    const resources = create("div", {className: "research-resources"});
    const links = create("div", {className: "research-formats"});
    for (const {href, label} of topic.links) links.append(researchLink(create, href, label, label));
    resources.append(create("h3", {text: "报告与数据"}), links);
    panel.append(resources);
  }
  return panel;
}

export function renderExperimentResults(target, data, helpers) {
  const {create} = helpers;
  const rows = data.summary ?? [];
  const topics = data.research_topics ?? [];
  if (!topics.length) {
    const panel = create("section", {className: "surface pad"});
    panel.append(create("h2", {text: "P8 冻结测试与科研图集"}), renderGallery(data.figures ?? [], create));
    if (rows.length) panel.append(p8Statistics(rows, helpers));
    target.replaceChildren(panel);
    return;
  }

  const index = create("section", {className: "research-index"});
  const pills = create("div", {className: "research-stat-pills"});
  for (const label of [
    "P0—P17 全阶段归档",
    topics.length + " 个研究主题",
    topics.reduce((n, t) => n + t.figures.length, 0) + " 项科研图件",
  ]) {
    pills.append(create("span", {className: "research-stat-pill", text: label}));
  }
  index.append(create("h2", {text: "科研成果总览"}), pills);
  const nav = create("nav", {className: "research-nav"});
  nav.setAttribute("aria-label", "实验结果目录");
  for (const topic of topics) {
    const link = create("a", {text: topic.nav});
    link.href = "#research-" + topic.id;
    nav.append(link);
  }
  index.append(nav);
  target.replaceChildren(index, ...topics.map((topic, idx) => renderResearchTopic(topic, idx, rows, helpers)));

  if (data.retrieval_v2_eval?.summaries?.length) {
    const v2Panel = create("section", {className: "surface pad research-topic"});
    v2Panel.append(
      create("h2", {text: "v2 结构分块 + MPS 重排 + LangChain/DeepSeek 对比（40 题 P14 基准）"}),
      create("p", {className: "small", text: "所有方案在版本与适用范围越界检查上均为 0 越界；v2_chunk_hybrid 将单次延迟降至 36.18 ms，v2_langchain_deepseek 引用忠实率 100%。"}),
      helpers.table(data.retrieval_v2_eval.summaries, [
        ["方案", "method"],
        ["Recall@5", (r) => helpers.fixed(r.recall_5, 4)],
        ["Recall@10", (r) => helpers.fixed(r.recall_10, 4)],
        ["NDCG@10", (r) => helpers.fixed(r.ndcg_10, 4)],
        ["MRR@10", (r) => helpers.fixed(r.mrr_10, 4)],
        ["完整依据通过率", (r) => helpers.fixed(r.complete_evidence_pass, 4)],
        ["组合题通过率", (r) => helpers.fixed(r.compositional_complete_pass, 4)],
        ["平均耗时(ms)", (r) => helpers.fixed(r.mean_latency_ms, 2)],
        ["越界数", "total_violations"],
      ]),
    );
    target.append(v2Panel);
  }

  const glossaryPanel = create("section", {className: "surface pad research-topic"});
  glossaryPanel.append(create("h2", {text: "方法与指标说明"}), create("p", {className: "small",
    text: "有效题数是实际参与计算的题数。排序指标只统计存在标注正例的题。热查询耗时按各实验的预编码条件单独解释。"}),
    glossary("P8 方法术语", Object.keys(methodsInfo).filter(key => rows.some(row => row.method === key)), methodsInfo, create),
    glossary("指标释义", Object.keys(metricsInfo), metricsInfo, create));
  target.append(glossaryPanel);
}
