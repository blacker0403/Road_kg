/* Render a connected view of the paths returned by the knowledge service. */
const RADIUS = 36;
const ANCHOR_RADIUS = 44;
const HOP_DISTANCE = 148;
const GRAPH_BACKGROUND = "#f7f9f7";

const nodeTypes = {
  STR: ["结构区间", "structure"], LYR: ["结构层", "structure"], MAT: ["路面材料", "structure"],
  TSEC: ["交通断面", "traffic"], TRF: ["交通记录", "traffic"], INSP: ["检测记录", "inspection"],
  MEVT: ["养护事件", "knowledge"], CASE: ["养护案例", "knowledge"], TRT: ["养护工法", "knowledge"],
  RULE: ["适用性规则", "knowledge"], DST: ["病害类型", "inspection"], IND: ["技术指标", "inspection"],
  CLS: ["规范条款", "source"], SREC: ["原始记录", "source"], SRC: ["来源文件", "source"],
};
const relationNames = {
  HAS_SEGMENT: "包含道路单元", HAS_STRUCTURE: "关联结构区间", HAS_LAYER: "包含结构层",
  CONTAINS_MATERIAL: "包含材料", COVERED_BY: "由交通断面覆盖", HAS_TRAFFIC_RECORD: "关联交通记录",
  HAS_INSPECTION: "关联检测", DERIVED_FROM: "来源于", AFFECTED_BY: "关联养护事件",
  PART_OF_CASE: "属于案例", BASED_ON_EVENT: "基于养护事件", HAS_RULE: "具有适用性规则", SUPPORTED_BY: "依据条款",
  EVALUATES_INDICATOR: "涉及指标", APPLICABLE_TO: "对应病害",
};

function labelFor(id, routes, treatments) {
  if (routes.has(id)) return {type: "路线", label: routes.get(id), kind: "road"};
  const segment = /^(.+)_(UP|DOWN)_([^_]+)_([\d.]+)_([\d.]+)$/.exec(id);
  if (segment && (routes.has(segment[1]) || /^[A-Z]\d+_/.test(id))) {
    const [, route, direction, lane, start, end] = segment;
    const stake = (meters) => "K" + Math.floor(meters / 1000) + "+" + String(meters % 1000).padStart(3, "0");
    const name = routes.get(route) ?? route;
    return {type: name + " · " + (direction === "UP" ? "上行" : "下行") + " " + lane + "车道",
      label: stake(start) + "～" + stake(end), caption: stake(start), category: name, kind: "road"};
  }
  const [prefix] = id.split("_");
  const [type, kind] = nodeTypes[prefix] ?? ["图谱节点", "knowledge"];
  const short = id.length > 24 ? id.slice(0, 17) + "…" : id;
  const value = nodeTypes[prefix] ? id.slice(prefix.length + 1) : id;
  const caption = value.length > 12 ? value.slice(0, 9) + "…" : value;
  return {type, label: treatments.get(id) ?? short, caption: treatments.get(id) ?? caption, kind};
}

export function mergePaths(paths) {
  const nodes = new Map();
  const edges = new Map();
  for (const [pathNumber, path] of paths.entries()) {
    for (const [depth, id] of path.nodes.entries()) {
      const node = nodes.get(id) ?? {id, depth: Infinity, paths: new Set()};
      if (depth < node.depth) {
        node.depth = depth;
        node.parent = path.nodes[depth - 1];
      }
      node.paths.add(pathNumber);
      nodes.set(id, node);
      if (depth === 0) continue;

      const previous = path.nodes[depth - 1];
      const type = path.relations[depth - 1];
      const edgeKey = path.edges?.[depth - 1];
      const [, head, tail] = (edgeKey ?? "").split("|", 3);
      // The stable key records Neo4j direction even when the path was traversed backwards.
      const reverse = head === id && tail === previous;
      const from = reverse ? id : previous;
      const to = reverse ? previous : id;
      const key = JSON.stringify([from, to, type]);
      const edge = edges.get(key) ?? {from, to, type, keys: new Set()};
      if (edgeKey) edge.keys.add(edgeKey);
      edges.set(key, edge);
    }
  }
  return {nodes, edges: [...edges.values()]};
}

function arrangeNodes(nodes) {
  const ordered = [...nodes.values()].sort((a, b) => b.depth - a.depth);
  const roots = [];
  for (const node of ordered) {
    node.children ??= [];
    node.weight = Math.max(1, node.children.reduce((sum, child) => sum + child.weight, 0));
    const parent = nodes.get(node.parent);
    if (parent) (parent.children ??= []).push(node);
    else roots.push(node);
  }

  // Reserve a sector for each branch so the shortest-path branches keep their neighbors.
  const totalWeight = roots.reduce((sum, node) => sum + node.weight, 0);
  const fullTurn = 2 * Math.PI;
  function place(group, start, span, weight) {
    for (const node of group) {
      const sector = span * node.weight / weight;
      const angle = start + sector / 2;
      const hop = roots.length === 1 ? node.depth : node.depth + 1;
      const distance = hop * Math.max(HOP_DISTANCE, totalWeight * (2 * RADIUS + 14) / fullTurn);
      node.x = distance * Math.cos(angle);
      node.y = distance * Math.sin(angle);
      node.radius = node.depth === 0 ? ANCHOR_RADIUS : RADIUS;
      const childSpan = node.depth === 0 && roots.length === 1 ? sector : sector * .57;
      const childStart = node.depth === 0 && roots.length === 1
        ? -Math.PI * (node.children[0]?.weight ?? 0) / node.weight
        : angle - childSpan / 2;
      place(node.children, childStart, childSpan, node.weight);
      start += sector;
    }
  }
  place(roots, -Math.PI / 2, fullTurn, totalWeight);
  const left = Math.min(...ordered.map(node => node.x - node.radius));
  const top = Math.min(...ordered.map(node => node.y - node.radius));
  const right = Math.max(...ordered.map(node => node.x + node.radius));
  const bottom = Math.max(...ordered.map(node => node.y + node.radius));
  const spanX = right - left;
  const spanY = bottom - top;
  const rotate = spanY > 1.25 * spanX;
  const width = Math.max(420, Math.ceil(rotate ? spanY : spanX) + 72);
  const height = Math.max(320, Math.ceil(rotate ? spanX : spanY) + 64);
  for (const node of ordered) {
    const x = node.x - (right + left) / 2;
    const y = node.y - (bottom + top) / 2;
    node.x = width / 2 + (rotate ? -y : x);
    node.y = height / 2 + (rotate ? x : y);
  }
  return {width, height};
}

export function renderKnowledgeGraph(target, paths, {
  create, routes, treatments, evidenceButton, showPath, nodeAction, appearance = {},
}) {
  const {nodes, edges} = mergePaths(paths);
  const relationLabel = (type) => appearance.relationNames?.[type] ?? relationNames[type] ?? type;
  for (const edge of edges) {
    edge.pending = [...edge.keys].some((key) => appearance.pendingEdges?.has(key));
  }
  const {width, height} = arrangeNodes(nodes);
  const pairs = new Map();
  for (const edge of edges) {
    const key = JSON.stringify([edge.from, edge.to].sort());
    const group = pairs.get(key) ?? [];
    group.push(edge);
    pairs.set(key, group);
  }
  for (const group of pairs.values()) {
    const spacing = group.length > 1 ? Math.min(14, 40 / (group.length - 1)) : 0;
    group.forEach((edge, index) => {
      edge.offset = (index - (group.length - 1) / 2) * spacing * (edge.from < edge.to ? 1 : -1);
    });
  }

  const panel = create("section", {className: "surface kg-panel"});
  const titleText = appearance.title ?? "知识图谱连接图";
  panel.setAttribute("aria-label", titleText);
  const header = create("header", {className: "kg-header"});
  const title = create("div");
  title.append(create("h2", {text: titleText}),
    create("p", {className: "small", text: appearance.summary
      ?? paths.length + " 条查询路径 · " + nodes.size + " 个节点 · " + edges.length + " 条连接"}));
  const toolbar = create("div", {className: "kg-tools"});
  const zoomOut = create("button", {text: "−"});
  const zoomIn = create("button", {text: "+"});
  const fit = create("button", {text: "适应画布"});
  const zoomText = create("output", {text: "100%"});
  for (const [button, label] of [[zoomOut, "缩小图谱"], [zoomIn, "放大图谱"], [fit, "适应画布"]]) {
    button.type = "button";
    button.setAttribute("aria-label", label);
  }
  toolbar.append(zoomOut, zoomText, zoomIn, fit);
  header.append(title, toolbar);

  const viewport = create("div", {className: "kg-viewport"});
  viewport.tabIndex = 0;
  viewport.style.setProperty("--kg-height", height + "px");
  viewport.setAttribute("aria-label", "图谱画布，可滚动或拖动空白处");
  const spacer = create("div", {className: "kg-spacer"});
  const plane = create("div", {className: "kg-plane"});
  const canvas = create("canvas", {className: "kg-lines"});
  canvas.setAttribute("aria-hidden", "true");
  const pixels = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.ceil(width * pixels);
  canvas.height = Math.ceil(height * pixels);
  canvas.style.width = width + "px";
  canvas.style.height = height + "px";
  plane.style.width = width + "px";
  plane.style.height = height + "px";
  const context = canvas.getContext("2d");
  context.scale(pixels, pixels);
  plane.append(canvas);
  spacer.append(plane);
  viewport.append(spacer);

  const legend = create("div", {className: "kg-legend"});
  for (const [kind, label] of appearance.legend ?? [
    ["anchor", "锚点路段"], ["road", "道路与结构"], ["inspection", "检测与病害"],
    ["traffic", "交通"], ["knowledge", "养护与规则"], ["source", "规范与来源"],
  ]) {
    const item = create("span", {className: "kg-legend-item"});
    const dot = create("span", {className: "kg-legend-dot"});
    dot.dataset.kind = kind;
    item.append(dot, create("span", {text: label}));
    legend.append(item);
  }
  if (edges.some((edge) => edge.pending)) {
    const item = create("span", {className: "kg-legend-item kg-pending-legend", text: "待复核关系"});
    legend.append(item);
  }

  const detail = create("div", {className: "kg-detail"});
  detail.setAttribute("aria-live", "polite");
  detail.append(create("p", {className: "small", text: appearance.hint
    ?? "拖动圆形节点调整布局，拖动空白处移动画布。点击节点查看关联路径和证据。"}));
  panel.append(header, legend, viewport, detail);
  target.append(panel);

  let active = null;
  function drawEdges() {
    context.clearRect(0, 0, width, height);
    const captions = [];
    context.font = "10px 'PingFang SC', 'Microsoft YaHei UI', sans-serif";
    context.textAlign = "center";
    for (const edge of edges) {
      const from = nodes.get(edge.from);
      const to = nodes.get(edge.to);
      const dx = to.x - from.x;
      const dy = to.y - from.y;
      const distance = Math.hypot(dx, dy);
      if (distance < from.radius + to.radius + 6) continue;
      const ux = dx / distance;
      const uy = dy / distance;
      const offset = edge.offset;
      const startRadius = Math.sqrt(from.radius ** 2 - offset ** 2) + 2;
      const endRadius = Math.sqrt(to.radius ** 2 - offset ** 2) + 2;
      const x = from.x + ux * startRadius - uy * offset;
      const y = from.y + uy * startRadius + ux * offset;
      const endX = to.x - ux * endRadius - uy * offset;
      const endY = to.y - uy * endRadius + ux * offset;
      const chosen = edge.from === active || edge.to === active;
      context.strokeStyle = context.fillStyle = edge.pending
        ? (active && !chosen ? "#ccb69a" : "#956118")
        : (chosen ? "#0f6e57" : active ? "#b8c7c2" : "#7c918c");
      context.lineWidth = chosen ? 2 : 1.2;
      context.setLineDash(edge.pending ? [5, 4] : []);
      context.beginPath();
      context.moveTo(x, y);
      context.lineTo(endX, endY);
      context.stroke();
      context.setLineDash([]);
      const angle = Math.atan2(dy, dx);
      context.beginPath();
      context.moveTo(endX, endY);
      for (const side of [-.53, .53]) {
        context.lineTo(endX - 9 * Math.cos(angle + side), endY - 9 * Math.sin(angle + side));
      }
      context.closePath();
      context.fill();
      const label = relationLabel(edge.type);
      const availableWidth = distance - startRadius - endRadius;
      if (availableWidth >= context.measureText(label).width * .78) {
        captions.push({x: (x + endX) / 2, y: (y + endY) / 2, angle: ux < 0 ? angle + Math.PI : angle,
          label, chosen, availableWidth});
      }
    }
    for (const {x, y, angle, label, chosen, availableWidth} of captions) {
      context.save();
      context.translate(x, y);
      context.rotate(angle);
      context.lineJoin = "round";
      context.lineWidth = 3;
      context.strokeStyle = GRAPH_BACKGROUND;
      context.strokeText(label, 0, -5, availableWidth);
      context.fillStyle = active && !chosen ? "#7a8d89" : "#2d4540";
      context.fillText(label, 0, -5, availableWidth);
      context.restore();
    }
  }

  function select(node) {
    active = node.id;
    const neighbors = new Set([active]);
    const connections = new Set();
    for (const edge of edges) {
      if (edge.from !== active && edge.to !== active) continue;
      const out = edge.from === active;
      neighbors.add(out ? edge.to : edge.from);
      const type = relationLabel(edge.type);
      const count = edge.keys.size;
      connections.add((out ? "→ " : "← ") + type + (count > 1 ? "（" + count + " 条关系）" : ""));
    }
    for (const item of nodes.values()) {
      item.button.setAttribute("aria-pressed", String(item.id === active));
      item.button.classList.toggle("kg-muted", !neighbors.has(item.id));
    }
    drawEdges();
    if (appearance.showNode) {
      appearance.showNode(node.id, detail);
      return;
    }

    const sources = new Map();
    const addSource = (id, locator) => {
      if (id || locator) sources.set(JSON.stringify([id, locator]), {id, locator});
    };
    const links = create("div", {className: "kg-related"});
    for (const number of node.paths) {
      const path = paths[number];
      path.nodes.filter(id => /^(?:SREC|SRC|CLS)_/.test(id)).forEach(id => addSource(id));
      for (const evidence of path.evidence ?? []) addSource(evidence.source_id, evidence.locator);
      const button = create("button", {className: "link-button", text: "路径 " + (number + 1)});
      button.type = "button";
      button.addEventListener("click", () => showPath(number));
      links.append(button);
    }
    detail.replaceChildren(create("h3", {text: node.type + " · " + node.label}),
      create("p", {className: "small identifier", text: node.id}),
      create("p", {text: [...connections].join("　")}), links);
    const action = nodeAction?.(node.id);
    if (action) links.prepend(action);
    if (sources.size) {
      const evidence = create("div", {className: "kg-related"});
      for (const source of sources.values()) evidence.append(evidenceButton(source.id, source.locator));
      detail.append(create("p", {className: "small", text: "关联路径中的证据"}), evidence);
    }
  }

  const nodeButtons = new Map();
  let draggedNode = null;
  for (const node of nodes.values()) {
    Object.assign(node, appearance.labelFor ? appearance.labelFor(node.id) : labelFor(node.id, routes, treatments));
    const button = create("button", {className: "kg-node"});
    button.type = "button";
    button.dataset.kind = node.kind;
    button.dataset.anchor = String(node.depth === 0);
    button.title = node.type + " · " + node.id;
    button.style.left = node.x + "px";
    button.style.top = node.y + "px";
    button.style.setProperty("--node-size", 2 * node.radius + "px");
    button.setAttribute("aria-pressed", "false");
    button.setAttribute("aria-label", node.type + " " + node.label);
    button.append(create("small", {text: node.category ?? node.type}),
      create("strong", {text: node.caption ?? node.label}));
    button.addEventListener("click", (event) => {
      if (!event.detail || draggedNode !== node) select(node);
    });
    node.button = button;
    nodeButtons.set(button, node);
    plane.append(button);
  }
  drawEdges();

  let zoom = 1;
  function setZoom(value, center = false) {
    const prior = zoom;
    const oldInset = parseFloat(spacer.style.marginTop) || 0;
    zoom = Math.max(.25, Math.min(2.25, value));
    const x = viewport.clientWidth / 2;
    const y = viewport.clientHeight / 2;
    const left = center ? (width * zoom / 2) - x : (viewport.scrollLeft + x) * zoom / prior - x;
    const inset = Math.max(0, (viewport.clientHeight - Math.ceil(height * zoom)) / 2);
    const top = center ? (height * zoom / 2) - y : (viewport.scrollTop + y - oldInset) * zoom / prior + inset - y;
    spacer.style.width = Math.ceil(width * zoom) + "px";
    spacer.style.height = Math.ceil(height * zoom) + "px";
    spacer.style.marginTop = inset + "px";
    plane.style.transform = "scale(" + zoom + ")";
    viewport.scrollTo(left, top);
    zoomText.value = Math.round(100 * zoom) + "%";
  }
  zoomOut.addEventListener("click", () => setZoom(zoom / 1.25));
  zoomIn.addEventListener("click", () => setZoom(zoom * 1.25));
  // Use the outer size so scrollbars shown while zoomed in do not shrink the fitted view.
  const fitGraph = () => setZoom(Math.min(1, (viewport.offsetWidth - 1) / width, (viewport.offsetHeight - 3) / height), true);
  fit.addEventListener("click", fitGraph);
  fitGraph();
  if (appearance.selectedId && nodes.has(appearance.selectedId)) select(nodes.get(appearance.selectedId));

  let gesture = null;
  viewport.addEventListener("pointerdown", (event) => {
    const button = event.target.closest(".kg-node");
    const node = nodeButtons.get(button);
    const onScrollbar = event.target === viewport
      && (event.offsetX >= viewport.clientWidth || event.offsetY >= viewport.clientHeight);
    if (gesture || event.button !== 0 || (!node && event.pointerType !== "mouse") || onScrollbar) return;
    draggedNode = null;
    if (!node) event.preventDefault();
    gesture = {pointer: event.pointerId, node, x: event.clientX, y: event.clientY,
      startX: node?.x ?? viewport.scrollLeft, startY: node?.y ?? viewport.scrollTop};
    (button ?? viewport).setPointerCapture(event.pointerId);
    if (!node) viewport.classList.add("kg-panning");
  });
  viewport.addEventListener("pointermove", (event) => {
    if (event.pointerId !== gesture?.pointer) return;
    const {node, x, y, startX, startY} = gesture;
    const dx = event.clientX - x;
    const dy = event.clientY - y;
    if (!node) {
      viewport.scrollTo(startX - dx, startY - dy);
      return;
    }
    if (!draggedNode && Math.hypot(dx, dy) < 4) return;
    draggedNode = node;
    const margin = node.radius + 4;
    node.x = Math.min(width - margin, Math.max(margin, startX + dx / zoom));
    node.y = Math.min(height - margin, Math.max(margin, startY + dy / zoom));
    node.button.style.left = node.x + "px";
    node.button.style.top = node.y + "px";
    node.button.classList.add("kg-dragging");
    drawEdges();
  });
  viewport.addEventListener("lostpointercapture", (event) => {
    if (event.pointerId !== gesture?.pointer) return;
    gesture.node?.button.classList.remove("kg-dragging");
    gesture = null;
    viewport.classList.remove("kg-panning");
  });
}
