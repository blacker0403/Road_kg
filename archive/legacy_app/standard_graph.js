const nodeTypes = {
  Standard: ["规范", "source"], SourceDocument: ["来源文件", "source"],
  StandardReference: ["引用规范", "source"], Article: ["条款", "source"],
  Table: ["表格", "source"], Formula: ["公式", "source"], Section: ["章节", "source"],
  Commentary: ["条文说明", "source"], Continuation: ["正文续文", "source"],
  Term: ["术语", "inspection"], PerformanceIndicator: ["指标", "inspection"],
  DistressType: ["病害", "inspection"], Treatment: ["工法", "knowledge"],
  ApplicabilityRule: ["规则", "knowledge"],
};
const relationNames = {
  HAS_PART: "包含", HAS_SOURCE: "原文来源", REFERENCES: "引用", MENTIONS: "提及",
  DEFINES: "定义", SUPPLEMENTS: "说明", SUPERSEDES: "替代", HAS_LOCAL_EDITION: "已有版本",
  HAS_SUB_INDICATOR: "分项指标", TERM_FOR_CONCEPT: "对应术语",
  HAS_REVIEWED_RULE: "已审核规则", RULE_FOR_TREATMENT: "适用工法", RULE_USES_INDICATOR: "使用指标",
  CANDIDATE_ENTITY_LINK: "术语归一候选", CANDIDATE_TERM_DEFINITION: "术语关联候选",
  CANDIDATE_REQUIRES: "前置/配套关系候选", CANDIDATE_EXCLUDES: "排除条件候选",
  CANDIDATE_HAS_THRESHOLD: "指标阈值候选", CANDIDATE_CONFLICTS_WITH: "跨标准冲突候选",
  CANDIDATE_APPLIES_TO_DISTRESS: "适用病害候选",
};
const reviewLabels = {
  pending_review: "待复核", pending: "待复核", approved: "已审核", active: "已审核",
  reviewed: "已审核", extracted: "原文抽取", registered: "已登记", reference_only: "仅引用",
  conflict: "冲突", quarantined: "已隔离",
};
const number = new Intl.NumberFormat("zh-CN");
const candidateEdge = (edge) => edge.type.startsWith("CANDIDATE_");
const hasSource = (node) => node.labels.some((label) =>
  ["Clause", "Standard", "SourceDocument", "ApplicabilityRule"].includes(label));

function displayNode(node) {
  const [type, kind] = nodeTypes[node.labels.includes("Commentary") ? "Commentary"
    : node.labels.find((label) => label !== "Clause" && nodeTypes[label])]
    ?? ["节点", "source"];
  const indicator = node.indicator_code === "PCI_STANDARD" ? "PCI" : node.indicator_code;
  return {
    type, kind, label: node.name || node.id,
    caption: node.clause_number?.replace("(条文说明)", "")
      || indicator || (node.labels.includes("ApplicabilityRule") ? reviewLabels[node.review_status] : node.name)
      || node.id,
  };
}

function graphPaths(graph) {
  const {anchor_id: anchor, edges} = graph;
  const opposite = (edge, id) => edge.source === id ? edge.target : edge.source;
  const edgeKey = (edge) => [edge.type, edge.source, edge.target].join("|");
  const primary = new Map();
  const paths = [{nodes: [anchor], relations: [], edges: []}];
  for (const edge of edges.filter((item) => !item.via)) {
    const neighbor = opposite(edge, anchor);
    const path = {nodes: [anchor, neighbor], relations: [edge.type], edges: [edgeKey(edge)]};
    paths.push(path);
    if (!primary.has(neighbor)) primary.set(neighbor, path);
  }
  for (const edge of edges.filter((item) => item.via)) {
    const previous = primary.get(edge.via);
    if (!previous) continue;
    paths.push({
      nodes: [...previous.nodes, opposite(edge, edge.via)],
      relations: [...previous.relations, edge.type],
      edges: [...previous.edges, edgeKey(edge)],
    });
  }
  return paths;
}

function sourceTable(raw, create) {
  const html = raw.match(/<table\b[^>]*>[\s\S]*?<\/table>/i);
  const table = create("table", {className: "standard-source-table"});
  if (html) {
    const template = document.createElement("template");
    template.innerHTML = html[0];
    for (const row of template.content.querySelector("table").rows) {
      const renderedRow = table.insertRow();
      for (const cell of row.cells) {
        const rendered = create(cell.tagName.toLowerCase(), {text: cell.textContent.trim()});
        rendered.colSpan = cell.colSpan;
        rendered.rowSpan = cell.rowSpan;
        renderedRow.append(rendered);
      }
    }
  } else {
    const lines = raw.split("\n").filter((line) => /^\s*\|/.test(line));
    if (lines.length < 2 || !/^\s*\|(?:\s*:?-+:?\s*\|)+\s*$/.test(lines[1])) return null;
    for (const [index, line] of [lines[0], ...lines.slice(2)].entries()) {
      const row = table.insertRow();
      for (const cell of line.trim().replace(/^\||\|$/g, "").split("|")) {
        row.append(create(index ? "td" : "th", {text: cell.trim()}));
      }
    }
  }
  if (!table.rows.length) return null;
  const container = create("div", {className: "table-wrap"});
  container.append(table);
  return container;
}

export function initializeStandardGraph({
  byId, create, request, envelopeStatus, setStatus, fillChoices, renderGraph, openEvidence, renderEnhancementBox, isActive, openEngineering,
}) {
  const form = byId("standard-graph-form");
  const searchStatus = byId("standard-graph-search-status");
  const graphStatus = byId("standard-graph-status");
  const map = byId("graph-map");
  const resultList = byId("standard-graph-results");
  const candidates = byId("standard-graph-candidates");
  const back = byId("standard-graph-back");
  const submit = form.querySelector("[type=submit]");
  const exampleLinks = create("div", {className: "standard-graph-actions"});
  const prior = [];
  let catalog;
  let loadingCatalog;
  let graph;
  let sequence = 0;

  function markAnchor(id) {
    for (const button of form.closest(".workspace").querySelectorAll("[data-anchor-id]")) {
      button.setAttribute("aria-pressed", String(button.dataset.anchorId === id));
    }
  }

  function action(text, click, style = "link-button") {
    const button = create("button", {className: style, text});
    button.type = "button";
    button.addEventListener("click", click);
    return button;
  }

  function review(status) {
    const label = create("span", {className: "standard-review", text: reviewLabels[status] ?? status});
    label.dataset.review = status;
    return label;
  }

  function evidenceMeta(result, evidence) {
    if (evidence.locator) result.append(create("p", {className: "small", text: evidence.locator}));
    if (evidence.pdf_page) result.append(create("p", {className: "small", text: "PDF 第 " + evidence.pdf_page + " 页"}));
    if (evidence.file_sha256) {
      const metadata = create("details", {className: "standard-evidence-meta"});
      metadata.append(create("summary", {text: "来源标识与文件哈希"}),
        create("p", {className: "small identifier", text: [evidence.source_id, evidence.file_sha256].filter(Boolean).join(" · ")}));
      result.append(metadata);
    }
  }

  function showSource(id) {
    return openEvidence(id, async (results, status) => {
      setStatus(status, "正在读取规范原文…");
      const reply = await request("get_standard_graph_evidence", {node_id: id});
      envelopeStatus(status, reply, reply.data);
      if (!reply.data) return;
      const data = reply.data;
      results.append(create("h3", {text: [data.version ?? data.standard_code, data.clause_number ?? data.name].filter(Boolean).join(" · ")}));
      if (data.review_status) results.append(review(data.review_status));
      evidenceMeta(results, data);
      if (data.applicable_scope) results.append(create("p", {className: "small", text: data.applicable_scope}));
      const raw = data.raw_text ?? data.raw_source_excerpt;
      const table = raw && data.labels.includes("Table") ? sourceTable(raw, create) : null;
      if (table) results.append(table);
      if (data.table_footnotes?.length) {
        const notes = create("ul", {className: "standard-table-notes"});
        for (const note of data.table_footnotes) notes.append(create("li", {text: note}));
        results.append(create("h3", {text: "表注"}), notes);
      }
      if (table) {
        const transcription = create("details", {className: "standard-evidence-meta"});
        transcription.append(create("summary", {text: "查看完整转写"}), create("pre", {text: raw}));
        results.append(transcription);
      } else if (raw) {
        results.append(create("pre", {text: raw}));
      }
      if (data.review_basis) results.append(create("p", {className: "small", text: data.review_basis}));
    });
  }

  function showEdge(edge, names) {
    return openEvidence(edge.id, (results) => {
      results.append(create("h3", {text: names.get(edge.source).name + " → " + names.get(edge.target).name}),
        create("p", {text: relationNames[edge.type] ?? edge.type}), review(edge.review_status));
      if (Number.isFinite(edge.score)) {
        results.append(create("p", {className: "small",
          text: [edge.model, "语义相似度 " + edge.score.toFixed(3)].filter(Boolean).join(" · ")}));
      }
      if (edge.condition_summary) {
        results.append(create("p", {className: "small", text: "抽取条件摘要：" + edge.condition_summary}));
      }
      if (candidateEdge(edge)) results.append(create("p", {className: "small", text: "待复核候选，仅供查阅。"}));
      for (const evidence of edge.evidence) {
        const section = create("section", {className: "record"});
        evidenceMeta(section, evidence);
        if (evidence.excerpt) section.append(create("pre", {text: evidence.excerpt}));
        results.append(section);
      }
    });
  }

  function draw(data) {
    map.replaceChildren();
    const names = new Map(data.nodes.map((node) => [node.id, node]));
    const pending = data.edges.filter(candidateEdge);
    renderGraph(map, graphPaths(data), {
      create,
      appearance: {
        title: "条款关系图",
        summary: data.nodes.length + " 个节点 · " + data.edges.length + " 条关系"
          + (candidates.checked ? " · " + pending.length + " 条待复核" : ""),
        hint: "点击节点查看相邻关系和证据。",
        selectedId: data.anchor_id,
        legend: [["anchor", "当前节点"], ["source", "规范与条文"], ["inspection", "指标、术语与病害"],
          ["knowledge", "工法与规则"]],
        labelFor: (id) => displayNode(names.get(id)),
        relationNames,
        pendingEdges: new Set(pending.map((edge) => [edge.type, edge.source, edge.target].join("|"))),
        showNode(id, detail) {
          const node = names.get(id);
          const context = [node.standard_code, displayNode(node).type].filter(Boolean).join(" · ");
          const heading = create("div", {className: "standard-heading"});
          heading.append(create("h3", {text: node.name ?? id}));
          if (node.review_status) heading.append(review(node.review_status));
          const controls = create("div", {className: "standard-graph-actions"});
          if (hasSource(node)) {
            const label = node.labels.includes("Clause") || node.labels.includes("ApplicabilityRule") ? "查看原文" : "查看来源";
            controls.append(action(label, () => showSource(id)));
          }
          if (node.labels.includes("Treatment")) {
            controls.append(action("查看工程路径", () => openEngineering(node)));
          }
          if (id !== data.anchor_id) controls.append(action("以此为中心展开", () => loadNode(id)));
          detail.replaceChildren(heading, create("p", {className: "small", text: context}), controls);
          const relations = create("ul", {className: "standard-graph-relations"});
          for (const edge of data.edges.filter((item) => item.source === id || item.target === id)) {
            const forward = edge.source === id;
            const neighbor = names.get(forward ? edge.target : edge.source);
            const row = create("li");
            row.append(create("span", {className: "small", text:
              (forward ? "→ " : "← ") + (relationNames[edge.type] ?? edge.type) + " · " + neighbor.name}));
            if (candidateEdge(edge)) row.append(review(edge.review_status));
            row.append(action("关系证据", () => showEdge(edge, names)));
            relations.append(row);
          }
          if (relations.children.length) detail.append(relations);
          else detail.append(create("p", {className: "empty", text: "该节点暂无可显示的关系。"}));
        },
      },
    });
  }

  async function loadNode(id, remember = true) {
    const current = ++sequence;
    setStatus(graphStatus, "正在读取规范图谱…");
    try {
      const answer = await request("retrieve_standard_graph", {node_id: id, include_candidates: candidates.checked});
      if (current !== sequence) return false;
      envelopeStatus(graphStatus, answer, answer.data);
      if (!answer.data) return false;
      if (remember && graph && graph.anchor_id !== id) prior.push(graph.anchor_id);
      graph = answer.data;
      back.hidden = !prior.length;
      if (isActive()) draw(graph);
      markAnchor(graph.anchor_id);
      if (graph.has_more) setStatus(graphStatus, "当前展示部分相邻关系，可以切换中心节点继续查看。");
      return true;
    } catch (error) {
      if (current === sequence) setStatus(graphStatus, error.message, "warning");
      return false;
    }
  }

  function renderCatalog(data) {
    const meta = byId("standard-graph-catalog");
    const counts = data.counts;
    meta.replaceChildren(exampleLinks);
    if (counts) {
      meta.prepend(create("p", {className: "small", text: [
        data.standards.length + " 份规范及管理文件", number.format(counts.relations) + " 条关系",
        number.format(counts.vectors) + " 条向量", data.encoder,
      ].join(" · ")}));
    }
    exampleLinks.replaceChildren();
    for (const entry of data.examples) {
      const link = action(entry.standard_code + " · " + entry.section_title.replace(/^[\d.]+\s+/, ""),
        async () => {
          if (await loadNode(entry.id) && isActive()) map.scrollIntoView({block: "nearest"});
        });
      link.dataset.anchorId = entry.id;
      exampleLinks.append(link);
    }
    fillChoices(form.elements.standard, data.standards, (row) => row.code,
      (row) => row.code === "GD-ADMIN-MEASURES" ? row.title : row.code);
    markAnchor(graph?.anchor_id);
  }

  async function activate(nodeId) {
    if (nodeId) loadNode(nodeId);
    if (catalog) {
      if (graph && !nodeId && isActive()) draw(graph);
      return;
    }
    if (loadingCatalog) return loadingCatalog;
    loadingCatalog = (async () => {
      setStatus(graphStatus, "正在读取已发布快照…");
      try {
        const reply = await request("standard_graph_catalog");
        envelopeStatus(graphStatus, reply, reply.data);
        if (!reply.data) return;
        catalog = reply.data;
        renderCatalog(catalog);
        if (catalog.vector_status === "unavailable") setStatus(searchStatus, reply.message, "warning");
        if (!graph && !sequence && catalog.examples.length) await loadNode(catalog.examples[0].id);
      } catch (error) {
        setStatus(graphStatus, error.message, "warning");
      }
    })();
    try {
      await loadingCatalog;
    } finally {
      loadingCatalog = null;
    }
  }

  function renderHits(hits) {
    byId("graph-workbench").dataset.results = String(Boolean(hits.length));
    resultList.hidden = !hits.length;
    resultList.replaceChildren(create("h2", {text: "匹配条款"}));
    const cards = create("div", {className: "cards"});
    for (const hit of hits) {
      const card = create("article", {className: "record standard-graph-hit"});
      const heading = create("header", {className: "standard-heading"});
      const scoreLabel = Number.isFinite(hit.rerank_score)
        ? "重排分 " + hit.rerank_score.toFixed(3)
        : "相似度 " + hit.score.toFixed(3);
      heading.append(create("h3", {text: hit.clause_type === "commentary" && !hit.clause_number.includes("条文说明")
        ? hit.clause_number + "（条文说明）" : hit.clause_number}),
        create("span", {className: "retrieval-score", text: scoreLabel}));
      const meta = create("div", {className: "standard-graph-actions"});
      meta.append(create("span", {className: "small", text: hit.standard_code}));
      if (hit.review_status) meta.append(review(hit.review_status));
      const controls = create("div", {className: "standard-graph-actions"});
      const openGraph = action("查看关系图", async () => {
        if (await loadNode(hit.clause_id) && isActive()) map.scrollIntoView({block: "nearest"});
      });
      openGraph.dataset.anchorId = hit.clause_id;
      controls.append(openGraph, action("查看原文", () => showSource(hit.clause_id)));
      card.append(heading, meta, create("p", {className: "standard-hit-snippet", text: hit.text}), controls);
      cards.append(card);
    }
    resultList.append(cards);
    markAnchor(graph?.anchor_id);
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = form.elements.text.value.trim();
    const enhanceBox = byId("standard-graph-enhance-box");
    if (enhanceBox) {
      enhanceBox.replaceChildren();
      enhanceBox.hidden = true;
    }
    if (!text) return setStatus(searchStatus, "请输入检索内容。", "warning");
    submit.disabled = true;
    const useEnhance = Boolean(form.elements.query_enhance?.checked);
    setStatus(searchStatus, useEnhance ? "正在执行 Query 增强与混合重排检索…" : "正在用本地编码器与重排检索…");
    try {
      const answer = await request("search_standard_graph", {
        text,
        standard: form.elements.standard.value || undefined,
        llm_assist: useEnhance,
        limit: 8,
      });
      if (answer.data?.query_enhancement && renderEnhancementBox) {
        renderEnhancementBox(enhanceBox, answer.data.query_enhancement);
      }
      envelopeStatus(searchStatus, answer, answer.data);
      renderHits(answer.data?.items ?? []);
    } catch (error) {
      setStatus(searchStatus, error.message, "warning");
    } finally {
      submit.disabled = false;
    }
  });
  candidates.addEventListener("change", () => { if (graph) loadNode(graph.anchor_id, false); });
  back.addEventListener("click", async () => {
    if (!prior.length) return;
    back.disabled = true;
    try {
      if (await loadNode(prior.at(-1), false)) prior.pop();
      back.hidden = !prior.length;
    } finally {
      back.disabled = false;
    }
  });
  return {activate, loadNode};
}
