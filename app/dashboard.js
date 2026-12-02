import {renderKnowledgeGraph} from "./knowledge_graph.js";
import {renderExperimentResults} from "./experiment_results.js";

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
let evidenceSequence = 0;

function create(tag, options = {}) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = shown(options.text);
  return node;
}

const views = {
  road: ["路段档案", "按路段追踪历年技术状况，核对工程记录和原始证据。"],
  norms: ["规范与案例", "查询规范原文与相似历史案例。"],
  graph: ["图谱路径", "从锚点查看节点、关系与来源。"],
  rules: ["适用性规则", "核对必要条件、缺失字段与对应规范。"],
  integrated: ["综合知识查询", "输入一个工程问题，联合查询路段档案、规范、案例、图谱和适用性规则。"],
  experiments: ["实验结果", "按研究主题查阅全阶段的科研图表、实测数据、证据边界和复现资料。"],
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

function linkedEvidence(id, locator, label) {
  if (!id && !locator) return create("span", {text: "—"});
  const button = create("button", {className: "link-button", text: label ?? id ?? "查看标注来源"});
  button.type = "button";
  if (locator) button.title = locator;
  button.addEventListener("click", () => openEvidence(id, locator));
  return button;
}

async function openEvidence(id, locator) {
  const sequence = ++evidenceSequence;
  const dialog = byId("evidence");
  const results = byId("evidence-results");
  const status = byId("evidence-status");
  byId("evidence-id").textContent = id ?? "";
  results.replaceChildren();
  if (locator) results.append(create("p", {className: "small", text: locator}));
  if (!dialog.open) dialog.showModal();
  setStatus(status, "正在获取来源记录…");
  try {
    const scope = timeScope();
    const envelope = await request("get_source_evidence", {
      ...scope, ...((!id || /^SRC_/.test(id)) && locator ? {locator} : {source_id: id}),
    });
    if (sequence !== evidenceSequence) return;
    envelopeStatus(status, envelope, envelope.data);
    if (envelope.data && Object.keys(envelope.data).length) {
      results.append(create("pre", {text: JSON.stringify(envelope.data, null, 2)}));
    }
  } catch (error) {
    if (sequence === evidenceSequence) setStatus(status, error.message, "warning");
  }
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

function standardCards(records, model, showProbability = true) {
  const cards = create("div", {className: "cards"});
  for (const record of records) {
    const card = create("article", {className: "record"});
    const heading = create("header", {className: "standard-heading"});
    const probability = calibratedProbability(record.rrf, model);
    const score = ["RRF 排序分 " + fixed(record.rrf, 5)];
    if (showProbability) {
      score.push(probability === null ? "无校准概率" : "标注相关概率 " + coverage(probability));
    }
    heading.append(create("h3", {text: record.standard ?? record.standard_version ?? record.id}),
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
  target.replaceChildren();
  const text = values.text.trim();
  const standard = values.standard.trim();
  const inCalibrationScope = scope.knowledge_time_mode === "retrospective"
    && !scope.as_of_date && !standard && !/(?:19|20)\d{2}\s*年/u.test(text.normalize("NFKC"));
  const envelope = await request("retrieve_standard", {...scope,
    text, standard: standard || undefined, limit: 8});
  const model = inCalibrationScope && items(envelope.data).length
    ? await request("rrf_calibration").then((res) => res.data?.model).catch(() => null)
    : null;
  envelopeStatus(status, withScope(envelope, scope), envelope.data);
  target.append(standardCards(items(envelope.data), model));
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
  envelopeStatus(status, withScope(envelope, scope), envelope.data);
  target.append(caseResults(items(envelope.data), caseDisplayChoices.norms));
});

bind("graph-form", "graph-status", async (values, status, scope) => {
  const target = byId("graph-results");
  const map = byId("graph-map");
  target.replaceChildren();
  map.replaceChildren();
  const envelope = await request("retrieve_knowledge_graph", {...scope, ...roadArg(values.road),
    hops: Number(values.hops), limit: 12});
  envelopeStatus(status, withScope(envelope, scope), envelope.data);
  renderGraphResults(items(envelope.data), map, target);
});

function renderGraphResults(paths, map, target) {
  const cards = [];
  for (const path of paths) {
    const card = create("article", {className: "record"});
    card.tabIndex = -1;
    const links = create("div", {className: "path"});
    (path.nodes ?? []).forEach((id, index) => {
      if (index > 0) links.append(create("span", {className: "edge", text: path.relations?.[index - 1] ?? "—"}));
      const node = create("span", {className: "node"});
      node.append(/^SREC_|^SRC_/.test(id) ? linkedEvidence(id) : create("span", {text: id}));
      links.append(node);
    });
    const sources = create("div", {className: "path-sources"});
    for (const row of path.evidence ?? []) {
      if (row.source_id || row.locator) sources.append(linkedEvidence(row.source_id, row.locator));
    }
    card.append(links);
    if (sources.children.length) card.append(sources);
    target.append(card);
    cards.push(card);
  }
  if (!paths.length) {
    target.append(create("p", {className: "empty", text: "当前条件下无可用图谱路径。"}));
    return;
  }
  renderKnowledgeGraph(map, paths, {
    create, routes: routeNames, treatments: treatmentNames, evidenceButton: linkedEvidence,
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
    card.append(heading, create("p", {
      className: "verdict" + (result.status === "applicable" ? "" : " attention"),
      text: states[result.status] ?? result.status,
    }));
    const missing = result.missing_fields ?? [];
    if (missing.length) card.append(create("p", {className: "small",
      text: "待核实字段 · " + missing.map((key) => readable ? ruleFieldNames[key] ?? key : key).join("、")}));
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
  const status = {
    assisted: model ? "OpenAI 辅助汇总 · " + model : "OpenAI 辅助汇总",
    local: "本地证据汇总",
    no_evidence: "当前查询没有可引用的证据。",
  };
  panel.append(create("p", {className: "small", text: status[answer.status]}));
  const enhancementMessage = {
    not_configured: "OpenAI 配置未启用。",
    unavailable: "OpenAI 暂不可用，已使用本地检索。",
  }[enhancement.status];
  if (enhancement.terms.length || enhancementMessage) {
    panel.append(create("p", {className: "small", text: enhancementMessage
      ?? "规范检索补充词 · " + enhancement.terms.join("、")}));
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

bind("integrated-form", "integrated-status", async (values, status, scope) => {
  const target = byId("integrated-results");
  target.replaceChildren();
  const question = values.question.trim();
  if (!question) throw new Error("请输入工程问题。");
  const segment = values.segment_id.trim();
  const inputs = ruleInputs(values.advanced);
  const envelope = await request("get_knowledge_context", {...scope, text: question,
    segment_id: segment || undefined, inputs, ...(values.llm_assist === "on" && {llm_assist: true}), limit: 5});
  const data = envelope.data;
  if (!data || !Object.keys(data).length) {
    envelopeStatus(status, withScope(envelope, scope), data);
    return;
  }
  if (data.llm) target.append(renderAssistant(data.llm));

  const segments = data.road_context?.segments ?? [];
  const inspections = data.inspection_history ?? [];
  const rules = data.rule_trace ?? [];
  const ruleMissing = new Set(rules.flatMap((rule) => rule.missing_fields ?? []));
  const missing = data.missing_information ?? [];
  const notices = missing.filter((item) => !ruleMissing.has(item));
  if (!segments.length && !data.segment_id && /这段|该段|本段/u.test(question)) {
    notices.unshift("请补充路线、方向、车道和桩号，或填入路段编号。");
  }
  const message = envelope.message === missing.join("；") ? undefined : envelope.message;
  envelopeStatus(status, withScope({...envelope, message}, scope), {missing_information: notices});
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

document.querySelectorAll("[data-view]").forEach((button) => {
  button.addEventListener("click", () => {
    const key = button.dataset.view;
    for (const name of Object.keys(views)) byId(name).hidden = name !== key;
    document.querySelectorAll("[data-view]").forEach((other) => other.removeAttribute("aria-current"));
    button.setAttribute("aria-current", "page");
    byId("page-title").textContent = views[key][0];
    byId("page-description").textContent = views[key][1];
    byId("query-time-controls").hidden = key === "experiments";
    if (key === "graph" || key === "rules") {
      const form = byId(key === "graph" ? "graph-form" : "rule-form");
      if (!form.elements.road.value) form.elements.road.value = currentRoad;
    }
    if (key === "experiments") loadExperiments();
    else if (location.hash === "#experiments" || location.hash.startsWith("#research-")) {
      history.replaceState(null, "", location.pathname + location.search);
    }
  });
});

if (location.hash === "#experiments" || location.hash.startsWith("#research-")) {
  document.querySelector('[data-view="experiments"]').click();
}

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
    fillChoices(byId("sample-segments"), data.example_segments, (row) => row.segment_id,
      (row) => row.label ?? [routeNames.get(row.route_id) ?? row.route_id, direction(row.direction_code),
        stake(row.start_stake_m)].filter(Boolean).join(" "));
    fillChoices(byId("sample-cases"), data.example_cases, (row) => row.case_id,
      (row) => row.label ?? (row.case_level === "parent_corridor_case"
        ? [routeNames.get(row.route_id) ?? row.route_id, "区间父案例",
          stake(row.start_stake_m) + "～" + stake(row.end_stake_m)].filter(Boolean).join(" ")
        : caseName(row.case_id)));
    fillChoices(byId("rule-form").elements.treatment_id, data.treatments,
      (row) => row.treatment_id ?? row.id, (row) => row.standard_name ?? row.name);
    const form = byId("road-form");
    currentRoad = sampleSegments.keys().next().value ?? "";
    if (currentRoad && !form.elements.road.value) {
      form.elements.road.value = currentRoad;
      form.requestSubmit();
    } else {
      envelopeStatus(byId("road-status"), envelope, data);
    }
  } catch {
    setStatus(byId("road-status"), "服务目录暂不可用。可以尝试输入已知路段编号。", "warning");
  }
}

initialize();
