import {renderKnowledgeGraph} from "./knowledge_graph.js?v=20261207-pred-s4";
import {renderExperimentResults} from "./experiment_results.js?v=20261207-pred-s4";
import {initializeStandardGraph} from "./standard_graph.js?v=20261207-pred-s4";
import {initializePrediction} from "./prediction_view.js?v=20261207-pred-s4";

const byId = (id) => document.getElementById(id);
const items = (data) => Array.isArray(data) ? data : data?.items ?? [];
const shown = (value) => value === null || value === undefined || value === "" ? "—" : String(value);
const fixed = (value, digits = 2) => Number.isFinite(value) ? value.toFixed(digits) : shown(value);
const fields = (form) => Object.fromEntries(new FormData(form));
const sampleSegments = new Map();
const routeNames = new Map();
const treatmentNames = new Map();
let currentRoad = "";
let context = null;
let roadTab = "history";
let experimentLoaded = false;
let graphMode = "standards";
let engineeringResult = null;
let engineeringAnchor = null;

function create(tag, options = {}) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = shown(options.text);
  return node;
}

const views = {
  road: ["路段档案", "按路段追踪历年技术状况，核对工程记录和原始证据。", "核心工作区"],
  norms: ["规范与案例", "查询规范原文与相似历史案例。", "专题检索与推理"],
  graph: ["知识图谱", "检索规范条款，或从路段、病害和工法追踪工程关系。", "专题检索与推理"],
  rules: ["适用性规则", "核对必要条件、缺失字段与对应规范。", "专题检索与推理"],
  prediction: ["性能预测", "查看下一年度评分、共形区间和可追溯的规范适用性预筛。", "专题检索与推理"],
  integrated: ["综合知识查询", "输入一个工程问题，联合查询路段档案、规范、案例、图谱和适用性规则。", "核心工作区"],
  experiments: ["实验结果", "按研究主题查阅全阶段的科研图表、实测数据、证据边界和复现资料。", "科研与评测"],
};

function setStatus(target, text = "", kind = "info") {
  target.textContent = text;
  target.dataset.kind = kind;
}

function timeScope() {
  const mode = byId("time-mode").value;
  const cutoff = byId("cutoff-date");
  if (mode === "strict_as_of" && !cutoff.value) {
    cutoff.focus();
    throw new Error("严格历史截面查询需要指定截止日。");
  }
  return {knowledge_time_mode: mode, ...(cutoff.value && {as_of_date: cutoff.value})};
}

function roadArg(value) {
  const text = value?.trim();
  if (!text) return {};
  return sampleSegments.has(text) || /^[A-Za-z0-9]+(?:_[A-Za-z0-9]+){3,}$/.test(text)
    ? {segment_id: text}
    : {text};
}

async function request(operation, payload) {
  const response = await fetch("/api/v1/" + operation, payload === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload),
  });
  const body = await response.json();
  if (!response.ok && !body.status) {
    const detail = body.detail;
    const message = Array.isArray(detail) ? detail.map((entry) => entry.msg).join("；") : detail?.message ?? detail;
    throw new Error(typeof message === "string" ? message : "请求失败（" + response.status + "）");
  }
  return body;
}

function envelopeStatus(node, envelope, data) {
  const notice = data?.missing_information;
  const text = [
    envelope.message,
    ...(Array.isArray(notice) ? notice : []),
  ].filter(Boolean);
  const fallback = {partial: "部分证据未返回。", unavailable: "当前服务不可用。", no_data: "当前条件下没有可用记录。"};
  setStatus(node, [...new Set(text)].join(" · ") || fallback[envelope.status] || "",
    ["partial", "unavailable"].includes(envelope.status) ? "warning" : "info");
}

function withScope(envelope, scope) {
  const cutoff = envelope.data?.as_of_date ?? scope.as_of_date;
  const label = scope.knowledge_time_mode === "strict_as_of" ? "严格历史截面" : "回顾性";
  return {...envelope, message: [envelope.message, label + (cutoff ? " · " + cutoff : "")].filter(Boolean).join(" · ")};
}

function bind(formId, statusId, makeRequest) {
  const form = byId(formId);
  const status = byId(statusId);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    setStatus(status, "正在查询…");
    try {
      await makeRequest(fields(form), status, timeScope());
    } catch (error) {
      setStatus(status, error.message, "warning");
    } finally {
      submit.disabled = false;
    }
  });
}

function sourceId(row) {
  return row.source_record_id ?? row.source_id ?? row.evidence_source_id;
}

function linkedEvidence(id, locator, label, scope) {
  if (!id && !locator) return create("span", {text: "—"});
  const button = create("button", {className: "link-button", text: label ?? id ?? "查看标注来源"});
  button.type = "button";
  if (locator) button.title = locator;
  button.addEventListener("click", () => openEvidence(id, locator, scope));
  return button;
}

async function displayEvidence(id, load, locator) {
  const dialog = byId("evidence");
  const body = byId("evidence-body");
  const status = create("div", {className: "status"});
  status.id = "evidence-status";
  status.setAttribute("role", "status");
  const results = create("div");
  results.id = "evidence-results";
  byId("evidence-id").textContent = id ?? "";
  body.replaceChildren(status, results);
  if (locator) results.append(create("p", {className: "small", text: locator}));
  if (!dialog.open) dialog.showModal();
  try {
    await load(results, status);
  } catch (error) {
    setStatus(status, error.message, "warning");
  }
}

function openEvidence(id, locator, scope) {
  return displayEvidence(id, async (results, status) => {
    setStatus(status, "正在获取来源记录…");
    const envelope = await request("get_source_evidence", {
      ...(scope ?? timeScope()), ...((!id || /^SRC_/.test(id)) && locator ? {locator} : {source_id: id}),
    });
    envelopeStatus(status, envelope, envelope.data);
    if (envelope.data && Object.keys(envelope.data).length) {
      results.append(create("pre", {text: JSON.stringify(envelope.data, null, 2)}));
    }
  }, locator);
}

function table(rows, columns, {evidence = false, message = "当前条件下没有记录。"} = {}) {
  if (!rows.length) return create("p", {className: "empty", text: message});
  const wrap = create("div", {className: "table-wrap"});
  const grid = create("table");
  const header = grid.createTHead().insertRow();
  for (const [title] of columns) {
    const th = create("th", {text: title});
    th.scope = "col";
    header.append(th);
  }
  if (evidence) header.append(create("th", {text: "原始证据"}));
  const body = grid.createTBody();
  for (const row of rows) {
    const line = body.insertRow();
    for (const [, get] of columns) {
      const td = line.insertCell();
      const value = typeof get === "function" ? get(row) : row[get];
      if (value instanceof Node) td.append(value);
      else td.textContent = shown(value);
    }
    if (evidence) line.insertCell().append(linkedEvidence(
      sourceId(row), row.source_locator ?? row.sample_source_locator ?? row.locator
    ));
  }
  wrap.append(grid);
  return wrap;
}

function stake(value) {
  if (!Number.isFinite(value)) return "—";
  const meters = String(value % 1000);
  return "K" + Math.floor(value / 1000) + "+" + meters.padStart(3, "0");
}

const direction = (code) => ({UP: "上行", DOWN: "下行"})[code] ?? shown(code);
const coverage = (ratio) => Number.isFinite(ratio) ? (ratio * 100).toFixed(1) + "%" : shown(ratio);

function caseName(id) {
  const unit = /^CASE_SUB_MEVT_(\d+)_(.+)_(UP|DOWN)_([^_]+)_([\d.]+)_([\d.]+)$/.exec(id);
  if (unit) {
    const [, , route, dir, lane, start, end] = unit;
    return [routeNames.get(route) ?? route, direction(dir), lane + "车道",
      stake(Number(start)) + "～" + stake(Number(end))].join(" ");
  }
  const event = /^CASE_(PAR|SUB)_MEVT_(\d+)(?:_|$)/.exec(id);
  if (event) {
    const level = event[1] === "PAR" ? "区间父案例" : "百米子案例";
    return level + " · 养护事件 " + event[2];
  }
  return "历史案例";
}

function labeledId(label, id) {
  if (!id) return "—";
  const node = create("span", {text: label});
  node.title = id;
  return node;
}

function calibratedProbability(score, model) {
  if (!model || !Number.isFinite(score) || score < model.score_min || score > model.score_max) return null;
  const logOdds = model.intercept + model.slope * (score - model.score_center) / model.score_scale;
  return 1 / (1 + Math.exp(-logOdds));
}

function roadData(data, tab) {
  const road = data.road_context ?? {};
  if (tab === "history") return [data.inspection_history ?? [], [
    ["年份", "evaluation_year"], ["检测类型", "source_table_type"], ["PQI", "pqi"],
    ["规范 PCI", "pci_standard"], ["修补 PCI", "pci_repaired"], ["RQI", "rqi"],
    ["RDI", "rdi"], ["SRI", "sri"], ["空间粒度", "spatial_granularity"],
  ]];
  if (tab === "distress") return [data.distress ?? [], [
    ["年份", "evaluation_year"], ["病害", "distress_name_cn"], ["严重度", "severity"],
    ["实测量", "measured_value"], ["单位", "unit"], ["数值状态", "value_state"],
  ]];
  if (tab === "structure") return [road.structures ?? [], [
    ["构造物", "raw_structure_category"], ["基层", "raw_base_category"],
    ["面层厚度（cm）", "surface_thickness_cm"], ["总厚度（cm）", "total_thickness_cm"],
    ["覆盖比例", (r) => coverage(r.coverage_ratio)], ["时效状态", "effective_time_status"],
  ]];
  if (tab === "traffic") return [road.traffic ?? [], [
    ["年份", "traffic_year"], ["断面", "toll_section_name"], ["交通量", "natural_traffic_veh_per_day"],
    ["单位", "traffic_metric_unit"], ["重车比例（%）", "heavy_vehicle_ratio_pct"],
    ["空间粒度", "spatial_granularity"],
  ]];
  return [data.maintenance_history ?? [], [
    ["标注年", "reported_year"], ["原始措施", "raw_measure_name"],
    ["施工日期", "start_date"], ["事件状态", "event_status"], ["冲突", "conflict_reason"],
    ["覆盖比例", (r) => coverage(r.coverage_ratio)],
  ]];
}

function renderRoadRecords() {
  if (!context) return;
  const [rows, columns] = roadData(context, roadTab);
  byId("record-count").textContent = rows.length + " 条记录";
  if (context.road_context?.segments?.length > 1) columns.unshift(["路段编号", "segment_id"]);
  byId("road-records").replaceChildren(table(rows, columns, {evidence: true}));
}

function renderRoad(data) {
  const summary = byId("road-summary");
  const results = byId("road-results");
  summary.replaceChildren();
  summary.hidden = true;
  results.hidden = !data;
  context = data;
  if (!data) return;
  const segments = data.road_context?.segments ?? [];
  const inspections = data.inspection_history ?? [];
  const years = [...new Set(inspections.map((row) => row.evaluation_year).filter(Number.isFinite))].sort();
  const segment = segments[0];
  if (segment) {
    const route = data.road_context?.routes?.find((r) => r.route_id === segment.route_id);
    const location = [route?.display_name ?? segment.route_id, direction(segment.direction_code),
      segment.lane_code ? segment.lane_code + " 车道" : ""].filter(Boolean).join(" · ");
    for (const [label, text] of [
      [segments.length > 1 ? "首个路段 · 共 " + segments.length + " 个" : "路段", location],
      ["桩号区间", stake(segment.start_stake_m) + " – " + stake(segment.end_stake_m)],
      ["检测年份", years.length > 1 ? years[0] + "–" + years.at(-1) : years[0] ?? "—"],
    ]) {
      const box = create("div", {className: "highlight"});
      box.append(create("span", {text: label}), create("strong", {text}));
      summary.append(box);
    }
    summary.hidden = false;
  }
  renderRoadRecords();
}

bind("road-form", "road-status", async (values, status, scope) => {
  renderRoad(null);
  currentRoad = values.road;
  const envelope = await request("get_knowledge_context", {...scope, ...roadArg(values.road), limit: 20});
  envelopeStatus(status, withScope(envelope, scope), envelope.data);
  renderRoad(envelope.data && Object.keys(envelope.data).length ? envelope.data : null);
});

document.querySelectorAll("[data-road-tab]").forEach((button) => {
  button.addEventListener("click", () => {
    roadTab = button.dataset.roadTab;
    document.querySelectorAll("[data-road-tab]").forEach((tab) => tab.setAttribute("aria-pressed", String(tab === button)));
    renderRoadRecords();
  });
});

function renderEnhancementBox(container, enhancement) {
  if (!container) return;
  if (!enhancement || (!enhancement.rewritten_queries?.length && !enhancement.expanded_terms?.length && enhancement.status === "disabled")) {
    container.replaceChildren();
    container.hidden = true;
    return;
  }
  const statusLabel = {
    enhanced: "DeepSeek Query 增强" + (enhancement.model ? " · " + enhancement.model : ""),
    local_fallback: "DeepSeek 不可用 · 已降级本地本体扩展",
    local: "本地本体词典扩展",
    disabled: "未启用 Query 增强",
  }[enhancement.status] ?? "Query 增强";

  const head = create("div", {className: "enhance-head"});
  head.append(create("span", {className: "rag-badge", text: statusLabel}));
  if (enhancement.detected_standard) {
    head.append(create("span", {className: "enhance-chip", text: "识别规范：" + enhancement.detected_standard}));
  }
  if (enhancement.detected_pavement_type) {
    const pavLabel = {asphalt: "沥青路面", cement: "水泥路面", composite: "复合路面"}[enhancement.detected_pavement_type] ?? enhancement.detected_pavement_type;
    head.append(create("span", {className: "enhance-chip", text: "路面类型：" + pavLabel}));
  }

  const body = [head];
  if (enhancement.rationale) {
    body.push(create("p", {className: "small", text: enhancement.rationale}));
  }
  if (enhancement.rewritten_queries?.length) {
    const row = create("div", {className: "enhance-chips"});
    row.append(create("span", {className: "small", text: "改写检索问法："}));
    for (const rq of enhancement.rewritten_queries) {
      row.append(create("span", {className: "enhance-chip", text: rq}));
    }
    body.push(row);
  }
  if (enhancement.expanded_terms?.length) {
    const row = create("div", {className: "enhance-chips"});
    row.append(create("span", {className: "small", text: "本体补充词："}));
    for (const term of enhancement.expanded_terms) {
      row.append(create("span", {className: "enhance-chip", text: term}));
    }
    body.push(row);
  }
  if (enhancement.sanitized_query && enhancement.sanitized_query !== enhancement.original_query) {
    body.push(create("p", {className: "small", text: "脱敏后送审文本：" + enhancement.sanitized_query}));
  }
  container.replaceChildren(...body);
  container.hidden = false;
}

function standardCards(records, model, showProbability = true) {
  const cards = create("div", {className: "cards"});
  for (const record of records) {
    const card = create("article", {className: "record"});
    const heading = create("header", {className: "standard-heading"});
    const probability = calibratedProbability(record.rrf, model);
    const score = [];
    if (Number.isFinite(record.rerank_score)) {
      score.push("重排分 " + fixed(record.rerank_score, 4));
    }
    if (Number.isFinite(record.rrf)) {
      score.push("RRF " + fixed(record.rrf, 5));
    }
    if (showProbability) {
      score.push(probability === null ? "无校准概率" : "标注相关概率 " + coverage(probability));
    }
    const title = [record.standard ?? record.standard_version ?? record.id, record.clause_number].filter(Boolean).join(" · ");
    heading.append(create("h3", {text: title}),
      create("span", {className: "retrieval-score", text: score.join(" · ")}));
    card.append(heading,
      create("blockquote", {text: record.raw_text ?? record.excerpt ?? record.text}),
      create("p", {className: "small", text: record.locator ?? record.source_locator}),
      linkedEvidence(sourceId(record), record.locator, "查看原始证据"));
    cards.append(card);
  }
  if (!cards.children.length) cards.append(create("p", {className: "empty", text: "无可用条款。"}));
  return cards;
}

bind("standard-form", "standard-status", async (values, status, scope) => {
  const target = byId("standard-results");
  const enhanceBox = byId("standard-enhance-box");
  target.replaceChildren();
  if (enhanceBox) {
    enhanceBox.replaceChildren();
    enhanceBox.hidden = true;
  }
  const text = values.text.trim();
  const standard = values.standard.trim();
  const useV2 = values.use_v2 === "on";
  const queryEnhance = values.query_enhance === "on";
  const inCalibrationScope = !useV2 && scope.knowledge_time_mode === "retrospective"
    && !scope.as_of_date && !standard && !/(?:19|20)\d{2}\s*年/u.test(text.normalize("NFKC"));
  if (useV2 && queryEnhance) setStatus(status, "正在执行 Query 增强与 v2 混合重排检索…");
  const envelope = await request("retrieve_standard", {
    ...scope,
    text,
    standard: standard || undefined,
    use_v2_index: useV2,
    use_reranker: useV2,
    include_pending_standards: useV2,
    llm_assist: useV2 && queryEnhance,
    limit: 8,
  });
  const rows = items(envelope.data);
  if (envelope.data?.query_enhancement) {
    renderEnhancementBox(enhanceBox, envelope.data.query_enhancement);
  }
  const model = inCalibrationScope && rows.length
    ? await request("rrf_calibration").then((res) => res.data?.model).catch(() => null)
    : null;
  const badge = byId("standard-tab-count");
  if (badge) {
    badge.textContent = String(rows.length);
    badge.hidden = false;
  }
  envelopeStatus(status, withScope(envelope, scope), envelope.data);
  target.append(standardCards(rows, model, !useV2));
});

const caseDisplayChoices = {norms: new Set(), integrated: new Set()};

function caseChange(delta) {
  if (!Number.isFinite(delta)) return "—";
  const amount = Math.abs(delta).toFixed(2);
  if (amount === "0.00") return "持平";
  return (delta > 0 ? "增加 " : "减少 ") + amount + " 分";
}

function caseMeasurement(before, after, delta) {
  if (!Number.isFinite(before) && !Number.isFinite(after)) return "—";
  const group = create("div", {className: "case-measurement"});
  group.append(create("span", {text: fixed(before) + " → " + fixed(after)}));
  if (Number.isFinite(delta)) {
    group.append(create("small", {className: "small", text: caseChange(delta)}));
  }
  return group;
}

const caseOptionalColumns = [
  ["前测年份", "before_eval_year"],
  ["养护标注年", "reported_year"],
  ["后测年份", "after_eval_year"],
  ["PCI（前→后）", (r) => caseMeasurement(r.pre_pci_standard, r.post_pci_standard)],
  ["PQI（前→后）", (r) => caseMeasurement(r.pre_pqi, r.post_pqi, r.observed_pqi_delta)],
  ["RQI（前→后）", (r) => caseMeasurement(r.pre_rqi, r.post_rqi, r.observed_rqi_delta)],
  ["RDI（前→后）", (r) => caseMeasurement(r.pre_rdi, r.post_rdi, r.observed_rdi_delta)],
  ["SRI（前→后）", (r) => caseMeasurement(r.pre_sri, r.post_sri, r.observed_sri_delta)],
  ["PSSI（前→后）", (r) => caseMeasurement(r.pre_pssi, r.post_pssi)],
];

function caseTable(records, selected) {
  return table(records, [
    ["历史案例", (r) => labeledId(caseName(r.case_id), r.case_id)],
    ["相似得分", (r) => fixed(r.score, 3)], ["信息覆盖", (r) => coverage(r.coverage)],
    ["等级", (r) => r.grade ? r.grade + " 级" : "—"],
    ["工程组", (r) => {
      const number = /^CGRP_(\d+)$/.exec(r.case_group_id);
      return labeledId(number ? "工程组 " + number[1] : "工程组", r.case_group_id);
    }],
    ["历史措施", (r) => {
      const name = treatmentNames.get(r.historical_treatment);
      if (!name) return labeledId("工法名称待核实", r.historical_treatment);
      const label = create("span", {text: name});
      label.title = r.historical_treatment;
      return label;
    }],
    ["观测 PCI 差（分）", (r) => caseChange(r.observed_pci_delta)],
    ...caseOptionalColumns.filter(([label]) => selected.has(label)),
  ], {evidence: true});
}

function caseResults(records, selected) {
  if (!records.length) return caseTable(records, selected);
  const panel = create("div", {className: "case-display"});
  const choices = create("fieldset", {className: "case-columns"});
  const options = create("div", {className: "case-column-options"});
  const results = create("div");
  for (const [label] of caseOptionalColumns) {
    const choice = create("label", {className: "check"});
    const checkbox = create("input");
    checkbox.type = "checkbox";
    checkbox.checked = selected.has(label);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) selected.add(label);
      else selected.delete(label);
      results.replaceChildren(caseTable(records, selected));
    });
    choice.append(checkbox, create("span", {text: label}));
    options.append(choice);
  }
  choices.append(create("legend", {text: "可选显示列"}), options);
  results.append(caseTable(records, selected));
  panel.append(choices, results);
  return panel;
}

bind("case-form", "case-status", async (values, status, scope) => {
  const target = byId("case-results");
  target.replaceChildren();
  const envelope = await request("retrieve_similar_cases", {...scope, case_id: values.case_id.trim(),
    level: values.level, cross_road: Boolean(values.cross_road), limit: 10});
  const rows = items(envelope.data);
  const badge = byId("case-tab-count");
  if (badge) {
    badge.textContent = String(rows.length);
    badge.hidden = false;
  }
  envelopeStatus(status, withScope(envelope, scope), envelope.data);
  target.append(caseResults(rows, caseDisplayChoices.norms));
});

function engineeringGraphVisible() {
  return graphMode === "paths" && !byId("graph").hidden;
}

function renderEngineeringResult() {
  if (!engineeringGraphVisible()) return;
  const target = byId("graph-results");
  const map = byId("graph-map");
  target.replaceChildren();
  map.replaceChildren();
  target.hidden = !engineeringResult;
  if (!engineeringResult) return;
  const {envelope, scope} = engineeringResult;
  renderGraphResults(items(envelope.data), map, target, {
    evidenceButton: (id, locator) => linkedEvidence(id, locator, undefined, scope),
    nodeAction: scope.knowledge_time_mode === "retrospective" && !scope.as_of_date
      ? (id) => /^(?:CLS|RULE|TRT)_/.test(id) ? standardGraphAction(id) : null
      : null,
  });
}

function standardGraphAction(id) {
  const button = create("button", {className: "link-button", text: "查看规范关系"});
  button.type = "button";
  button.addEventListener("click", () => selectGraphMode("standards", id));
  return button;
}

bind("graph-form", "graph-status", async (values, status, scope) => {
  engineeringResult = null;
  renderEngineeringResult();
  const text = values.road.trim();
  if (!text) return setStatus(byId("graph-status"), "请输入路段、病害或工法。", "warning");
  const treatmentId = engineeringAnchor?.label === text
    ? engineeringAnchor.id : /^TRT_[A-Z0-9_]+$/.test(text) ? text : null;
  const anchor = treatmentId ? {treatment_id: treatmentId} : roadArg(text);
  const envelope = await request("retrieve_knowledge_graph", {...scope, ...anchor,
    hops: Number(values.hops), limit: 12});
  engineeringResult = {envelope, scope};
  envelopeStatus(status, withScope(envelope, scope), envelope.data);
  renderEngineeringResult();
});

function renderGraphResults(paths, map, target, {evidenceButton = linkedEvidence, nodeAction} = {}) {
  const cards = [];
  for (const [index, path] of paths.entries()) {
    const card = create("article", {className: "record"});
    card.tabIndex = -1;
    const head = create("div", {className: "path-card-head"});
    const hops = path.relations?.length ?? Math.max(0, (path.nodes?.length ?? 1) - 1);
    head.append(
      create("span", {className: "path-index", text: "路径 " + (index + 1)}),
      create("span", {className: "path-hops", text: hops + " 跳"})
    );
    const links = create("div", {className: "path"});
    (path.nodes ?? []).forEach((id, nodeIndex) => {
      if (nodeIndex > 0) links.append(create("span", {className: "edge", text: path.relations?.[nodeIndex - 1] ?? "—"}));
      const node = create("span", {className: "node"});
      node.append(/^SREC_|^SRC_/.test(id) ? evidenceButton(id) : create("span", {text: id}));
      links.append(node);
    });
    const sources = create("div", {className: "path-sources"});
    for (const row of path.evidence ?? []) {
      if (row.source_id || row.locator) sources.append(evidenceButton(row.source_id, row.locator));
    }
    card.append(head, links);
    if (sources.children.length) card.append(sources);
    target.append(card);
    cards.push(card);
  }
  if (!paths.length) {
    target.append(create("p", {className: "empty", text: "当前条件下无可用图谱路径。"}));
    return;
  }
  renderKnowledgeGraph(map, paths, {
    create, routes: routeNames, treatments: treatmentNames, evidenceButton, nodeAction,
    showPath(number) {
      for (const card of cards) card.classList.remove("path-selected");
      cards[number].classList.add("path-selected");
      cards[number].focus({preventScroll: true});
      cards[number].scrollIntoView({block: "nearest"});
    },
  });
}

const states = {
  applicable: "适用", not_applicable: "不适用", insufficient_information: "信息不足",
  conflict: "条件冲突", unavailable: "不可用",
};

function ruleInputs(text) {
  if (!text.trim()) return {};
  try {
    const inputs = JSON.parse(text);
    if (inputs !== null && typeof inputs === "object" && !Array.isArray(inputs)) return inputs;
  } catch {
    // Report the same error for malformed JSON and non-object values.
  }
  throw new Error("补充字段需要有效的 JSON 对象。");
}

const ruleFieldNames = {
  highway_grade: "公路等级", pavement_type: "路面类型", maintenance_stage: "养护阶段",
  rut_depth_mm: "车辙深度（mm）", rut_filled_before_sealing: "封层前是否已填充车辙",
  untreated_severe_crack_or_pothole: "是否存在未处治的严重裂缝或坑槽",
  pci: "PCI", rqi: "RQI", rdi: "RDI", sri: "SRI",
};

function ruleCards(results, readable = false) {
  if (!results.length) return create("p", {className: "empty", text: "无可执行的规则判断。"});
  const cards = document.createDocumentFragment();
  for (const result of results) {
    const card = create("article", {className: "record"});
    const name = readable ? treatmentNames.get(result.treatment_id) : null;
    const heading = create("h3", {text: name ?? result.treatment_id});
    if (name) heading.title = result.treatment_id;
    const verdict = create("span", {
      className: "verdict" + (result.status === "applicable" ? "" : " attention"),
      text: states[result.status] ?? result.status,
    });
    verdict.dataset.status = result.status;
    const header = create("div", {className: "verdict-header"});
    header.append(heading, verdict);
    card.append(header);
    const missing = result.missing_fields ?? [];
    if (missing.length) {
      const callout = create("div", {className: "missing-callout"});
      callout.append(create("span", {className: "missing-label", text: "待核实字段"}));
      const chips = create("div", {className: "missing-chips"});
      for (const key of missing) {
        chips.append(create("span", {className: "field-chip", text: readable ? ruleFieldNames[key] ?? key : key}));
      }
      callout.append(chips);
      card.append(callout);
    }
    for (const rule of result.rules ?? []) {
      const details = create("details");
      details.append(create("summary", {text: rule.standard + " · " + rule.rule_id}),
        create("blockquote", {text: rule.excerpt}),
        linkedEvidence(sourceId(rule), rule.locator, "查看规则来源"),
        create("pre", {text: JSON.stringify(rule.checks, null, 2)}));
      card.append(details);
    }
    cards.append(card);
  }
  return cards;
}

bind("rule-form", "rule-status", async (values, status, scope) => {
  const target = byId("rule-results");
  target.replaceChildren();
  const placeholder = byId("rule-placeholder");
  if (placeholder) placeholder.hidden = true;
  const inputs = ruleInputs(values.advanced);
  for (const metric of ["pci", "rqi", "rdi", "sri"]) {
    if (values[metric] !== "") inputs[metric] = {value: Number(values[metric]), unit: "index_0_100"};
  }
  const envelope = await request("check_applicability", {...scope, ...roadArg(values.road),
    treatment_id: values.treatment_id, inputs, limit: 10});
  envelopeStatus(status, withScope(envelope, scope), envelope.data);
  target.append(ruleCards(items(envelope.data)));
});

function evidencePanel(title, count) {
  const panel = create("details", {className: "surface pad integrated-panel"});
  const heading = create("summary");
  heading.append(create("strong", {text: title}), create("span", {className: "small", text: count + " 条"}));
  panel.append(heading);
  return panel;
}

function renderAssistant({model, query_enhancement: enhancement, answer}) {
  const panel = create("section", {className: "surface pad"});
  panel.append(create("h2", {text: "回答摘要"}));
  const modelMessage = {
    completed: "OpenAI 已参与证据汇总" + (model ? " · " + model : ""),
    no_selection: "OpenAI 未选出证据，已展示本地摘要。",
    unavailable: "OpenAI 暂不可用，已使用本地检索。",
    not_configured: "服务端缺少 OpenAI 配置，已使用本地检索。",
    no_evidence: "当前查询没有可引用的证据，已跳过 OpenAI 摘要。",
  }[answer.model_status];
  const status = {
    assisted: "OpenAI 辅助汇总", local: "本地证据汇总", no_evidence: "当前查询没有可引用的证据。",
  }[answer.status];
  panel.append(create("p", {className: "small", text: modelMessage ?? status}));
  if (enhancement.terms.length) {
    panel.append(create("p", {className: "small", text: "规范检索补充词 · " + enhancement.terms.join("、")}));
  }
  if (!answer.items.length && !answer.limitations.length) {
    panel.append(create("p", {text: "请补充管养路段、桩号或要查的工法，或调整查询年份。"}));
  }
  for (const item of answer.items) {
    const article = create("article", {className: "record"});
    article.append(create("p", {text: item.text}));
    for (const source of item.sources) {
      const id = source.locator && /^SREC_/.test(source.id ?? "") ? null : source.id;
      article.append(linkedEvidence(id, source.locator, source.id ?? "查看来源"));
    }
    panel.append(article);
  }
  for (const notice of answer.limitations) {
    panel.append(create("p", {className: "small", text: notice}));
  }
  return panel;
}

function renderSafeAnswerBody(markdownText) {
  const box = create("div", {className: "rag-answer"});
  for (const rawLine of String(markdownText ?? "").split("\n")) {
    const line = rawLine.trim();
    if (!line) continue;
    if (line.startsWith("#")) {
      box.append(create("h3", {text: line.replace(/^#+\s*/, "")}));
    } else if (/^[-*]\s+/.test(line)) {
      box.append(create("p", {className: "rag-bullet", text: "• " + line.replace(/^[-*]\s+/, "").replace(/\*\*/g, "")}));
    } else {
      box.append(create("p", {text: line.replace(/\*\*/g, "")}));
    }
  }
  return box;
}

function renderRagSynthesis(data) {
  const panel = create("section", {className: "surface pad"});
  const head = create("header", {className: "standard-heading"});
  head.append(create("h2", {text: "DeepSeek + LangGraph 综合解答"}));
  const rag = data.rag_synthesis ?? {};
  const badges = create("div", {className: "enhance-chips"});
  badges.append(
    create("span", {
      className: "rag-badge",
      text: rag.grounding_verified ? "引用校验通过 ✓" : "存在待核实引用",
    }),
    create("span", {
      className: "enhance-chip",
      text: {normative_synthesis: "规范综合（私有数据本地隔离）", strict_local: "纯本地汇总"}[rag.privacy_mode] ?? rag.privacy_mode ?? "normative_synthesis",
    }),
  );
  if (data.timings_ms) {
    const totalMs = Object.values(data.timings_ms).reduce((a, b) => a + Number(b || 0), 0);
    badges.append(create("span", {className: "enhance-chip", text: "总耗时 " + Math.round(totalMs) + " ms"}));
  }
  head.append(badges);
  panel.append(head);

  if (data.query_enhancement) {
    const enhBox = create("div", {className: "enhance-preview"});
    renderEnhancementBox(enhBox, data.query_enhancement);
    panel.append(enhBox);
  }

  panel.append(renderSafeAnswerBody(rag.answer_markdown));

  const cards = data.evidence_cards ?? [];
  if (cards.length) {
    const cardDetails = create("details", {className: "extra", open: false});
    cardDetails.append(create("summary", {text: "查看引用证据卡（" + cards.length + " 张）"}));
    const list = create("div", {className: "cards"});
    for (const card of cards) {
      const item = create("article", {className: "record"});
      const cHead = create("header", {className: "standard-heading"});
      cHead.append(
        create("h3", {text: "[" + card.id + "] " + card.kind}),
        create("span", {
          className: "enhance-chip",
          text: card.privacy_scope === "public_normative" ? "公开规范/规则" : "本地工程事实",
        }),
      );
      item.append(cHead, create("p", {text: card.text}));
      for (const src of card.sources ?? []) {
        const id = src.locator && /^SREC_/.test(src.id ?? "") ? null : src.id;
        item.append(linkedEvidence(id, src.locator, src.id ?? "查看来源"));
      }
      list.append(item);
    }
    cardDetails.append(list);
    panel.append(cardDetails);
  }
  return panel;
}

byId("integrated-enhance-btn")?.addEventListener("click", async () => {
  const form = byId("integrated-form");
  const status = byId("integrated-status");
  const preview = byId("integrated-enhance-preview");
  const text = form.elements.question.value.trim();
  if (!text) return setStatus(status, "请输入工程问题后再预览 Query 增强。", "warning");
  setStatus(status, "正在运行 DeepSeek Query 增强…");
  try {
    const resp = await request("enhance_query", {
      text,
      segment_id: form.elements.segment_id.value.trim() || undefined,
    });
    renderEnhancementBox(preview, resp.data);
    setStatus(status, "Query 增强预览完成。");
  } catch (error) {
    setStatus(status, error.message, "warning");
  }
});

bind("integrated-form", "integrated-status", async (values, status, scope) => {
  const target = byId("integrated-results");
  target.replaceChildren();
  const question = values.question.trim();
  if (!question) throw new Error("请输入工程问题。");
  const segment = values.segment_id.trim();
  const inputs = ruleInputs(values.advanced);
  const useRag = values.use_rag === "on";
  const queryEnhance = values.query_enhance === "on";
  const privacyMode = values.privacy_mode || "normative_synthesis";
  if (useRag) setStatus(status, "正在运行 LangGraph 多源检索与 DeepSeek 综合解答…");
  const envelope = useRag
    ? await request("rag_query", {
      ...scope,
      text: question,
      segment_id: segment || undefined,
      inputs,
      llm_assist: true,
      query_enhance: queryEnhance,
      privacy_mode: privacyMode,
      use_v2_index: true,
      use_reranker: true,
      include_pending_standards: true,
      limit: 6,
    })
    : await request("get_knowledge_context", {
      ...scope,
      text: question,
      segment_id: segment || undefined,
      inputs,
      limit: 5,
    });
  const data = envelope.data;
  if (!data || !Object.keys(data).length) {
    const message = [envelope.message, useRag && "无法取得本地证据，未生成摘要。"].filter(Boolean).join(" · ");
    envelopeStatus(status, withScope({...envelope, message}, scope), data);
    return;
  }
  if (data.rag_synthesis) target.append(renderRagSynthesis(data));
  else if (data.llm) target.append(renderAssistant(data.llm));

  const segments = data.road_context?.segments ?? [];
  const inspections = data.inspection_history ?? [];
  const rules = data.rule_trace ?? [];
  const ruleMissing = new Set(rules.flatMap((rule) => rule.missing_fields ?? []));
  const missing = data.missing_information ?? [];
  const summaryNotices = new Set(data.llm?.answer.limitations);
  const notices = missing.filter((item) => !ruleMissing.has(item) && !summaryNotices.has(item));
  if (useRag && !data.rag_synthesis) notices.unshift("本次未返回 RAG 综合回答，以下为本地检索结果。");
  if (!segments.length && !data.segment_id && /这段|该段|本段/u.test(question)) {
    notices.unshift("请补充路线、方向、车道和桩号，或填入路段编号。");
  }
  const message = envelope.message === missing.join("；") ? undefined : envelope.message;
  envelopeStatus(status, withScope({...envelope, message}, scope), {missing_information: notices});
  const profiles = data.route_profiles ?? [];
  if (profiles.length) {
    const panel = create("section", {className: "surface pad"});
    const columns = [["路段", "display_name"]];
    if (profiles.some((row) => Object.hasOwn(row, "lane_count"))) {
      columns.push(["车道数", (row) => row.lane_count ?? "未核实"]);
    }
    if (profiles.some((row) => Object.hasOwn(row, "highway_grade"))) {
      columns.push(["公路技术等级", (row) => row.highway_grade ?? "未核实"]);
    }
    panel.append(create("h2", {text: "路线档案"}), table(profiles, columns, {evidence: true}));
    target.append(panel);
  }
  const lengths = data.route_lengths ?? [];
  if (lengths.length) {
    const panel = create("section", {className: "surface pad"});
    panel.append(create("h2", {text: "路线长度"}), table(lengths, [
      ["路段", "display_name"], ["长度（km）", (row) => fixed(row.route_length_km, 3)],
      ["原始证据", (row) => linkedEvidence(row.source_locator ? null : row.source_record_id,
        row.source_locator, "查看来源")],
    ]));
    target.append(panel);
  }
  if (rules.length) {
    const panel = create("section", {className: "surface pad"});
    panel.append(create("h2", {text: "规则校核结果"}));
    if (segments.length === 1) {
      const road = segments[0];
      const name = routeNames.get(road.route_id) ?? road.route_id;
      panel.append(create("p", {className: "small",
        text: [name, direction(road.direction_code), road.lane_code + " 车道",
          stake(road.start_stake_m) + "～" + stake(road.end_stake_m)].join(" · ")}));
    }
    const cards = create("div", {className: "cards"});
    cards.append(ruleCards(rules, true));
    panel.append(cards);
    const used = Object.entries(data.rule_inputs ?? {});
    if (used.length) {
      const detail = create("details", {className: "extra"});
      detail.append(create("summary", {text: "查看用于校核的工况及来源"}));
      detail.append(table(used, [
        ["校核字段", ([key]) => ruleFieldNames[key] ?? key],
        ["输入值", ([, value]) => typeof value === "boolean" ? (value ? "是" : "否")
          : value && typeof value === "object" ? [shown(value.value), value.unit].filter(Boolean).join(" ") : value],
        ["来源", ([key]) => {
          if (Object.hasOwn(inputs, key)) return "本次输入";
          const id = data.rule_input_inspections?.[key];
          const row = id && inspections.find((item) => item.inspection_id === id);
          return row ? linkedEvidence(sourceId(row), row.source_locator, "查看检测来源") : "路段档案";
        }],
      ]));
      panel.append(detail);
    }
    target.append(panel);
  }

  const [rows, columns] = roadData(data, "history");
  if (segments.length > 1) columns.unshift(["路段编号", "segment_id"]);
  const factsPanel = evidencePanel("路段检测记录", inspections.length);
  factsPanel.open = !rules.length && rows.length > 0;
  factsPanel.append(table(rows, columns, {evidence: true}));
  target.append(factsPanel);

  const maintenance = data.route_maintenance;
  if (maintenance) {
    const panel = evidencePanel("路线养护标注", maintenance.groups.length);
    panel.open = true;
    const {start_year: start, end_year: end, years} = maintenance;
    const period = years.length ? years.join("、") + " 年"
      : start ? start + "–" + end + " 年" : end ? "截至 " + end + " 年" : "档案所覆盖年份";
    panel.append(create("p", {className: "small", text: maintenance.display_name + " · " + period + " · 按养护标注年"}));
    panel.append(table(maintenance.groups, [
      ["标注年", "reported_year"], ["原始措施", "raw_measure_name"], ["区间记录数", "annotation_count"],
      ["状态", (row) => ({conflict: "标注存在冲突", reported: "原表有标注"}[row.event_status] ?? row.event_status)],
    ], {evidence: true, message: "所查范围内未检出养护标注。"}));
    target.append(panel);
  } else if (data.maintenance_history?.length) {
    const [records, maintenanceColumns] = roadData(data, "maintenance");
    const panel = evidencePanel("路段养护记录", records.length);
    panel.append(table(records, maintenanceColumns, {evidence: true}));
    target.append(panel);
  }

  const clauses = data.retrieved_clauses ?? [];
  const clausePanel = evidencePanel("规范条款", clauses.length);
  clausePanel.append(standardCards(clauses, null, false));
  target.append(clausePanel);

  const paths = data.graph?.paths ?? [];
  const graphPanel = evidencePanel("图谱路径", paths.length);
  if (paths.length) {
    const map = create("div");
    const list = create("div", {className: "path-list"});
    graphPanel.append(map, list);
    // Fit the graph only once the container is visible and has a measurable size.
    graphPanel.addEventListener("toggle", () => {
      if (graphPanel.open && !map.children.length) renderGraphResults(paths, map, list);
    });
  } else {
    const message = data.graph?.status === "service_error" ? "图谱服务暂不可用。" : "当前条件下无可用图谱路径。";
    graphPanel.append(create("p", {className: "empty", text: message}));
  }
  target.append(graphPanel);

  const cases = data.retrieved_cases ?? [];
  if (cases.length || /案例|相似/u.test(question)) {
    const casePanel = evidencePanel("相似历史案例", cases.length);
    casePanel.append(caseResults(cases, caseDisplayChoices.integrated));
    target.append(casePanel);
  }
});

async function loadExperiments() {
  if (experimentLoaded) return;
  const status = byId("experiment-status");
  const target = byId("experiment-results");
  setStatus(status, "正在读取科研图表和实验结果…");
  try {
    const envelope = await request("experiments");
    const data = envelope.data ?? {};
    envelopeStatus(status, envelope, data);
    if (!data.research_topics?.length && !data.summary?.length && !data.figures?.length) return;
    renderExperimentResults(target, data, {create, table, fixed, labeledId});
    if (location.hash.startsWith("#research-")) byId(location.hash.slice(1))?.scrollIntoView();
    experimentLoaded = true;
  } catch (error) {
    setStatus(status, error.message, "warning");
  }
}

const prediction = initializePrediction({
  byId, create, request, timeScope, setStatus, fillChoices, table, fixed, stake,
  direction, linkedEvidence, ruleFieldNames,
});

function openDefaultRoad() {
  const form = byId("road-form");
  if (!currentRoad || form.elements.road.value) return false;
  form.elements.road.value = currentRoad;
  form.requestSubmit();
  return true;
}

document.querySelectorAll("[data-view]").forEach((button) => {
  button.addEventListener("click", () => {
    const key = button.dataset.view;
    for (const name of Object.keys(views)) byId(name).hidden = name !== key;
    document.querySelectorAll("[data-view]").forEach((other) => other.removeAttribute("aria-current"));
    button.setAttribute("aria-current", "page");
    byId("page-title").textContent = views[key][0];
    byId("page-description").textContent = views[key][1];
    const category = byId("page-category");
    if (category) category.textContent = views[key][2];
    byId("query-time-controls").hidden = key === "experiments" || (key === "graph" && graphMode === "standards");
    if (key === "road") openDefaultRoad();
    if (key === "rules") {
      const form = byId("rule-form");
      if (!form.elements.road.value) form.elements.road.value = currentRoad;
    }
    if (key === "experiments") loadExperiments();
    else if (key === "graph") selectGraphMode(linkedGraphMode() ?? graphMode);
    else if (key === "prediction") {
      if (location.hash !== "#prediction") history.replaceState(null, "", "#prediction");
      prediction.activate();
    } else if (location.hash === "#prediction" || location.hash === "#experiments" ||
               linkedGraphMode() || location.hash.startsWith("#research-")) {
      history.replaceState(null, "", location.pathname + location.search);
    }
  });
});

document.querySelectorAll("[data-norms-tab]").forEach((button) => {
  button.addEventListener("click", () => {
    const targetTab = button.dataset.normsTab;
    document.querySelectorAll("[data-norms-tab]").forEach((tab) => {
      tab.setAttribute("aria-pressed", String(tab === button));
    });
    const standardPanel = byId("norms-standard-panel");
    const casePanel = byId("norms-case-panel");
    if (standardPanel) standardPanel.hidden = targetTab !== "standard";
    if (casePanel) casePanel.hidden = targetTab !== "cases";
  });
});

byId("time-mode")?.addEventListener("change", (event) => {
  const controls = byId("query-time-controls");
  if (controls) controls.dataset.timeMode = event.target.value;
});

byId("evidence")?.addEventListener("click", (event) => {
  if (event.target === event.currentTarget) event.currentTarget.close();
});

function fillChoices(element, values, id, label) {
  for (const row of values ?? []) {
    const key = typeof row === "string" ? row : id(row);
    if (!key) continue;
    const option = create("option");
    option.value = key;
    option.textContent = typeof row === "string" ? row : label(row) ?? key;
    element.append(option);
  }
}

const standardGraph = initializeStandardGraph({
  byId, create, request, envelopeStatus, setStatus, fillChoices,
  renderGraph: renderKnowledgeGraph, openEvidence: displayEvidence,
  renderEnhancementBox,
  isActive: () => graphMode === "standards" && !byId("graph").hidden,
  openEngineering(node) {
    const form = byId("graph-form");
    engineeringAnchor = {label: node.name || node.id, id: node.id};
    form.elements.road.value = engineeringAnchor.label;
    selectGraphMode("paths");
    form.requestSubmit(form.querySelector('[type="submit"]'));
  },
});

const graphModes = document.querySelectorAll("[data-graph-mode]");

function selectGraphMode(mode, nodeId) {
  graphMode = mode;
  for (const button of graphModes) {
    const active = button.dataset.graphMode === mode;
    button.setAttribute("aria-pressed", String(active));
    byId(button.getAttribute("aria-controls")).hidden = !active;
  }
  byId("query-time-controls").hidden = mode === "standards";
  byId("graph-workbench").dataset.mode = mode;
  byId("standard-graph-controls").hidden = mode !== "standards";
  byId("standard-graph-status").hidden = mode !== "standards";
  byId("graph-map").replaceChildren();
  history.replaceState(null, "", mode === "standards" ? "#knowledge-graph" : "#graph");
  if (mode === "standards") {
    byId("graph-results").hidden = true;
    standardGraph.activate(nodeId);
  } else {
    const road = byId("graph-form").elements.road;
    if (!road.value) road.value = currentRoad;
    renderEngineeringResult();
  }
}

for (const button of graphModes) {
  button.addEventListener("click", () => {
    if (graphMode !== button.dataset.graphMode) selectGraphMode(button.dataset.graphMode);
  });
}

function linkedGraphMode() {
  if (["#knowledge-graph", "#standard-graph"].includes(location.hash)) return "standards";
  if (location.hash === "#graph") return "paths";
}

function openLinkedView() {
  if (linkedGraphMode()) document.querySelector('[data-view="graph"]').click();
  if (location.hash === "#prediction") document.querySelector('[data-view="prediction"]').click();
  if (location.hash === "#experiments" || location.hash.startsWith("#research-")) {
    document.querySelector('[data-view="experiments"]').click();
  }
}

window.addEventListener("hashchange", openLinkedView);
openLinkedView();

async function initialize() {
  try {
    const envelope = await request("catalog");
    const data = envelope.data ?? {};
    for (const row of data.routes ?? []) routeNames.set(row.route_id, row.display_name);
    for (const row of data.treatments ?? []) {
      const key = row.treatment_id ?? row.id;
      const name = row.standard_name ?? row.name;
      if (key && name) treatmentNames.set(key, name);
    }
    for (const row of data.example_segments ?? []) {
      sampleSegments.set(typeof row === "string" ? row : row.segment_id, row);
    }
    const predictions = new Set(Array.from(byId("sample-segments").options, (option) => option.value));
    const exampleSegments = (data.example_segments ?? []).filter((row) => !predictions.has(row.segment_id ?? row));
    fillChoices(byId("sample-segments"), exampleSegments, (row) => row.segment_id,
      (row) => row.label ?? [routeNames.get(row.route_id) ?? row.route_id, direction(row.direction_code),
        stake(row.start_stake_m)].filter(Boolean).join(" "));
    fillChoices(byId("sample-cases"), data.example_cases, (row) => row.case_id,
      (row) => row.label ?? (row.case_level === "parent_corridor_case"
        ? [routeNames.get(row.route_id) ?? row.route_id, "区间父案例",
          stake(row.start_stake_m) + "～" + stake(row.end_stake_m)].filter(Boolean).join(" ")
        : caseName(row.case_id)));
    fillChoices(byId("rule-form").elements.treatment_id, data.treatments,
      (row) => row.treatment_id ?? row.id, (row) => row.standard_name ?? row.name);
    currentRoad = sampleSegments.keys().next().value ?? "";
    if (!byId("graph-form").elements.road.value) byId("graph-form").elements.road.value = currentRoad;
    if (!byId("prediction").hidden || !openDefaultRoad()) {
      envelopeStatus(byId("road-status"), envelope, data);
    }
  } catch {
    setStatus(byId("road-status"), "服务目录暂不可用。可以尝试输入已知路段编号。", "warning");
  }
}

initialize();
