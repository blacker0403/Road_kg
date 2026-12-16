// All text, including imported column names, model prose and evidence, stays in text nodes.
const $ = id => document.getElementById(id);
const all = selector => [...document.querySelectorAll(selector)];
const API = "/api/v5";
const ROAD = "road_kg_default";
const enc = encodeURIComponent;
const number = (v, digits = 0) => v == null || !Number.isFinite(+v) ? "—" :
  (+v).toLocaleString("zh-CN", {maximumFractionDigits:digits});
const wan = n => n == null ? "—" : number(n / 10000, 5) + " 万元";
const percent = n => n == null ? "—" : number(n * 100, 1) + "%";
const fmt = value => value == null ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value);
const label = (map, id) => Object.hasOwn(map, id) ? map[id] : id;
const tiers = {empty:"通用知识", no_fwd:"缺部分弯沉", no_history:"历史不足", pci_only:"仅 PCI", full:"指标齐备"};
const profiles = {pro:"Pro", standard:"Standard", offline:"Offline"};
const growthScenarios = {baseline:"基准", low:"低增长", medium:"中增长", high:"高增长"};
const sources = {model_raw:"模型原稿", model_augmented:"模型回答与本地资料", model_repaired:"修订稿", model_partial:"局部保留", local_direct:"本地直答", local_fallback:"本地回退"};
const topics = {identity:"模型身份", profiles:"运行模式", overview:"养护能力", tools:"工具清单", usage:"使用方法",
  parameters:"参数与默认值", clock:"当前时间"};
const outcomes = {preserved:"保留原答", supplemented:"保留并补充", repaired:"模型修订后通过", partial:"保留已核对的部分",
  overridden:"由本地答复替换", rejected:"未通过核验"};
const directReasons = {runtime_facts:"补充当前配置或工具信息", clarification_required:"需澄清指代",
  plan_guard:"按已保存的方案核对", verification_failed:"存在未核实的说法", delivery_guard:"尚未确认导出",
  delivery_result:"按实际导出结果答复"};
const tools = {query_engineering_facts:"工程事实", search_domain_knowledge:"规范检索", run_deontic_screening:"工法筛查",
  optimize_combinatorial_voi:"补测组合", predict_pavement_performance:"实时预测", query_archived_forecast:"归档预测",
  compute_smaa_ranking:"SMAA-2 排序", analyze_treatment_lcca:"寿命周期费用", solve_sectional_portfolio:"连片优化",
  compare_portfolio_plans:"方案对比", inspect_engineering_ledger:"台账查阅"};
const modes = {live_inference:"实时推理", archived_query:"归档查询", live_optimization:"实时优化", counterfactual:"反事实情景"};
const reasons = {unknown_receipt:"引用了不存在的回执", numeric_mismatch:"数值与依据不符", invalid_claim_binding:"声明无法定位",
  execution_mode_mismatch:"执行方式不符", mixed_plan_versions:"混用了方案版本", ood_warning_missing:"缺少外推提示",
  unsupported_citation:"引用依据不足", unsupported_capability:"模型或工具标识与当前可用范围不符", unbound_quantity:"原答中有数字缺少依据",
  invalid_receipt:"回执无效", inactive_plan:"引用了非活动方案"};
let state = {}, projects = [], capabilities, llm, busy = false, revision = 0, timer;

function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  for (const item of children.flat()) {
    if (item == null || item === false) continue;
    node.append(item instanceof Node ? item : document.createTextNode(String(item)));
  }
  return node;
}
function svgNode(tag, attrs = {}, title) {
  const node = document.createElementNS($("icon-road").namespaceURI, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (title != null) node.textContent = title;
  return node;
}
function icon(name) {
  const svg = svgNode("svg", {"aria-hidden":"true"});
  svg.append(svgNode("use", {href:"#icon-" + name}));
  return svg;
}
function button(title, fn, cls = "", symbol) {
  const b = el("button", cls, symbol && icon(symbol), title);
  b.type = "button";
  b.onclick = () => Promise.resolve().then(fn).catch(error => toast(error.message));
  return b;
}
const note = (message, cls = "notice") => el("p", cls, message);
const loading = message => el("div", "loading", message);
const tag = (message, cls = "") => el("span", "tag " + cls, message);
const disclosure = (title, ...content) => el("details", "", el("summary", "", title), ...content);
const details = (title, data) => disclosure(title, el("pre", "", JSON.stringify(data, null, 2)));
const panel = (symbol, title, ...children) => el("section", "panel", el("div", "head", el("h3", "", icon(symbol), title)), ...children);
const metrics = entries => el("div", "metrics", entries.map(([key, value]) => el("div", "", key, el("strong", "", fmt(value)))));
const badges = r => el("div", "tagline", tag(label(modes, r.execution_mode), "mode"),
  r.source_execution_mode && tag("原始" + label(modes, r.source_execution_mode)), r.cached_reuse && tag("缓存复用"),
  r.is_counterfactual && tag("反事实", "warn"));
function table(headers, rows) {
  const tr = (cells, type) => el("tr", "", cells.map(c => el(type, "", c instanceof Node ? c : fmt(c))));
  const box = el("div", "scroll", el("table", "", el("thead", "", tr(headers, "th")), el("tbody", "", rows.map(row => tr(row, "td")))));
  box.tabIndex = 0;
  return box;
}
function options(input, entries, selected) {
  input.replaceChildren(...entries.map(([value, name]) => new Option(name, value, false, String(selected) === String(value))));
}
function select(id, title, entries, value, change) {
  const input = el("select");
  input.name = input.id = id;
  options(input, entries, value);
  if (change) input.onchange = () => change(input.value);
  return el("label", "", title, input);
}
function input(name, title, value, bounds = {}) {
  const field = Object.assign(el("input"), {type:"number", step:"any", name, value:value ?? "", ...bounds});
  return el("label", "", title, field);
}
function query(path, params = {}) {
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) if (value != null && value !== "") search.set(name, value);
  return API + path + (search.size ? "?" + search : "");
}
function projectURL(suffix, params) { return query(`/projects/${enc(state.meta.project_id)}/${suffix}`, params); }
function sessionURL(suffix = "", params) { return query(`/sessions/${enc(state.sid)}${suffix}`, params); }
async function api(url, data) {
  const init = data instanceof FormData ? {method:"POST", body:data} : data ?
    {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)} : {};
  const response = await fetch(url, init);
  const result = await response.json().catch(() => null);
  if (!response.ok) {
    const reason = result?.detail;
    throw new Error(Array.isArray(reason) ? reason.map(e => e.loc.at(-1) + " · " + e.msg).join("，") : reason || `请求失败（${response.status}）`);
  }
  return result;
}
const view = (key, params) => api(projectURL(key, params));
function toast(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => $("toast").hidden = true, 4800);
}
function updateMode() {
  const id = $("profile").value;
  const local = capabilities.profiles[id].mode === "offline";
  const status = local ? "离线运行" : !llm.ready ? "模型未配置" : llm.used >= llm.max_calls ? "额度已用完" : profiles[id] + " · 在线";
  $("ai-badge").textContent = status;
  $("ai-badge").classList.toggle("warn", !local && (!llm.ready || llm.used >= llm.max_calls));
  $("quota").textContent = `${llm.used} / ${llm.max_calls} 次`;
  $("profile").title = local ? "本轮仅使用本地工具" : "仅发送脱敏问题和必要的结构化摘要";
}
async function health() {
  const response = await api(query("/health"));
  llm = response.llm;
  capabilities = response.capabilities;
  const chosen = $("profile").value || llm.default_profile;
  options($("profile"), Object.entries(capabilities.profiles).map(([key, spec]) =>
    [key, spec.model ? `${profiles[key]} (${spec.model})` : profiles[key]]), chosen);
  updateMode();
}
function setBusy(locked) {
  busy = locked;
  for (const id of ["profile", "sessions", "project", "new-session", "import-button"]) $(id).disabled = busy;
  $("send").disabled = busy || !state.sid || !$("message").value.trim();
  all("[data-task], [data-view=science], #solve button[type=submit]").forEach(b => b.disabled = busy || !state.sid);
}
function sidebar(open) {
  $("sidebar").classList.toggle("open", open);
  $("menu-button").setAttribute("aria-expanded", String(open));
  $("scrim").hidden = !open;
}
function showView(name) {
  $("dialogue").hidden = name !== "dialogue";
  $("science").hidden = name !== "science";
  all("[data-view]").forEach(b => b.setAttribute("aria-pressed", String(name === b.dataset.view)));
}
function tasks(meta) {
  const general = [["book","查阅养护规范","查规范，微表处对路面抗滑和车辙有哪些适用条件？"],
    ["route","讨论车辙成因","如何区分车辙的成因和基层变形？"], ["upload","准备项目资料","导入检测数据需要哪些字段？"]];
  if (!meta.unit_count) return general;
  const road = meta.project_id === ROAD;
  const rows = [["route","养护需求初筛",`请分析${road ? "广云高速" : meta.route_ids[0]}的养护需求并做工法初筛。`],
    ["chart",road ? "五年衰减预测" : "次年路况预测", road ? "未来五年衰减最快的路段有哪些？" : "请预测次年路面性能，并说明外推风险。"],
    general[0]];
  if (meta.completeness_tier !== "pci_only") {
    rows.push(["stack","候选单元排序","只做本项目的 SMAA 排序，给出前 5 名。"]);
    if (road) rows.push(["filter","500 万元连片试排","请按 500 万元预算试排连片投资组合。"]);
    rows.push(["book","年度报告与台账","生成年度养护建议报告和六张台账。"]);
  }
  return rows;
}
function renderProject() {
  const m = state.meta;
  $("project-badge").textContent = m.project_id === ROAD ? "默认路网" : m.project_id === "empty" ? "空项目" : m.project_id;
  $("tier").textContent = label(tiers, m.completeness_tier);
  options($("project"), projects.map(p => [p.project_id, p.project_id === ROAD ? "默认路网" : p.project_id === "empty" ? "空项目" : p.project_id]), m.project_id);
  $("quick-tasks").replaceChildren(...tasks(m).map(([symbol, title, text]) => {
    const b = button(title, () => send(text), "", symbol);
    b.dataset.task = title;
    return b;
  }));
  const stats = m.unit_count ? [["路线", m.route_ids.length + " 条"], ["登记单元", number(m.unit_count) + " 个"],
    ["检测年份", [...new Set([m.years[0], m.years.at(-1)])].join(" – ")]] : [["资料范围", "规范与工法"]];
  $("project-stats").replaceChildren(el("div", "caption", icon("database"), "项目概况"),
    ...stats.map(([k,v]) => el("div", "row", k, el("b", "", v))));
  if (m.import_issues?.missing_markers) $("project-stats").append(note(
    `${number(m.import_issues.missing_markers)} 个指标标为缺测，已保留原始标记。`,"fine"));
  if (m.import_issues?.count || m.import_issues?.excluded_observations) $("project-stats").append(note(
    `导入时发现 ${m.import_issues.count} 项异常，排除 ${m.import_issues.excluded_observations} 条观测。详见项目内 import_issues.jsonl。`,"diagnostic"));
}
function constraints() {
  const c = state.constraints;
  const entries = !state.meta.unit_count ? ["通用知识"] : [
    c.route_ids.length ? c.route_ids.map(routeName).join("、") : "全网",
    c.segment_ids.length ? `${c.segment_ids.length} 个单元` : null,
    c.budget_yuan ? "预算 " + wan(c.budget_yuan) : null,
    c.excluded_treatments.length ? "禁用 " + c.excluded_treatments.map(methodName).join("、") : null,
    c.allowed_treatments ? "允许 " + c.allowed_treatments.map(methodName).join("、") : null, state.latest];
  $("constraints").replaceChildren(...entries.filter(Boolean).map(text => el("span", "", text)));
}
function welcome() {
  const m = state.meta;
  const starters = tasks(m).slice(0,3).map(([symbol, title, text]) => {
    const b = button(text, () => send(text), "", symbol);
    b.dataset.task = title;
    b.append(icon("arrow"));
    return b;
  });
  return el("div", "welcome", $("landscape").content.cloneNode(true),
    el("h2", "", m.unit_count ? "从哪段路开始分析？" : "今天想讨论哪类养护问题？"),
    note(m.unit_count ? `已接入 ${m.route_ids.length} 条路线、${number(m.unit_count)} 个单元。可先查路况，再比较养护方案。` :
      "可以直接讨论工法、查阅规范，也可以导入本地检测表。", "intro"),
    el("div", "starters", starters));
}
const routeName = id => label(state.catalog.route_names, id);
const methodName = id => label(state.catalog.treatments, id);
const routes = () => state.meta.route_ids.map(id => [id, routeName(id)]);
const plans = () => [...(state.catalog.archived_available ? [["archived", "归档方案"]] : []),
  ...state.catalog.plans.map(p => [p.plan_id, `${p.plan_id} · ${wan(p.budget_yuan)}`])];
async function chooseProject(id, fresh = false, sid = null) {
  sidebar(false);
  showView("dialogue");
  const s = state = {meta:projects.find(p => p.project_id === id), tab:"forecast", turns:[], constraints:{}};
  ++revision;
  setBusy(true);
  $("feed").replaceChildren(loading("正在打开项目…"));
  $("constraints").replaceChildren();
  $("bench").replaceChildren();
  $("message").value = "";
  renderProject();
  try {
    const [{sessions}, catalog] = await Promise.all([api(query("/sessions", {project_id:id})), view("plans")]);
    if (s !== state) return;
    s.catalog = catalog;
    if (fresh || !sessions.length) sessions.unshift(await api(query("/sessions"), {project_id:id}));
    s.sid = sid || sessions[0].session_id;
    options($("sessions"), sessions.map((row, i) => [row.session_id, `会话 ${sessions.length-i} · ${row.created_at ?
      new Date(row.created_at).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}) : "刚刚创建"}`]), s.sid);
    const history = await api(sessionURL());
    if (s !== state) return;
    s.turns = history.turns;
    s.constraints = history.constraints;
    s.latest = history.latest_plan_id;
    s.plan = s.latest || (catalog.archived_available ? "archived" : catalog.latest_plan_id);
    s.route = s.constraints.route_ids[0] || s.meta.route_ids[0];
    s.segment = s.constraints.segment_ids[0];
    const last = s.turns.at(-1);
    if (last && last.latest_plan_id === s.latest) syncContext(last);
    else if (s.latest) s.tab = "optimization";
    renderFeed();
    constraints();
  } catch (e) {
    s.sid = null;
    $("feed").replaceChildren(note(e.message, "error"));
  } finally { setBusy(false); }
}

function drawer(title, ...body) {
  $("drawer-title").textContent = title;
  $("drawer-body").replaceChildren(...body);
  if (!$("drawer").open) $("drawer").showModal();
  $("drawer").scrollTop = 0;
}
function openReceipt(r) {
  const result = r.result;
  const ids = new Set(["units","decisions","rapid_decay","annual","forecasts","rankings","options","workorders","rows"]
    .flatMap(key => result[key] || []).map(row => row.segment_id).filter(Boolean));
  drawer(`[${r.receipt_id}] ${label(tools, r.tool_name)}`, badges(r), el("section", "", el("h3", "", r.summary),
      note(r.unit_and_scope, "fine"), note(r.data_source + " · " + r.input_data_version, "fine")),
    ...(result.cards || []).map(c => el("article", "", el("h4", "", c.standard, " ", c.clause_number),
      el("p", "", c.text), note(`${c.review_status} · ${c.source_locator}`, "fine"))),
    el("div", "flex", [...ids].slice(0,12).map(unitLink)),
    details("来源索引", r.evidence_refs), details("工具参数", r.params), details("完整结构化回执", r));
}
function reference(t, id) {
  const r = t.receipts.find(row => row.receipt_id === id);
  return r ? button(`[${id}]`, () => openReceipt(r), "evidence") : `[${id}]`;
}
function prose(t) {
  const body = el("div", "prose");
  // Only local emphasis and references resolving to this very turn are interactive.
  for (const text of t.answer.split(/\n\n+/)) {
    const p = el("p");
    for (const part of text.split(/(\[E\d+\]|\*\*[^*\n]+\*\*)/g)) {
      if (/^\[E\d+\]$/.test(part)) p.append(reference(t, part.slice(1,-1)));
      else if (part.startsWith("**") && part.endsWith("**")) p.append(el("strong", "", part.slice(2,-2)));
      else p.append(document.createTextNode(part));
    }
    body.append(p);
  }
  return body;
}
function renderTurn(t) {
  const verified = t.receipts.length > 0 && t.verification.ok;
  const status = !t.receipts.length ? "无工程回执" : verified ? "工程回执已核验" : "工程回执未通过";
  const local = t.final_source === "local_fallback" || t.final_source === "model_partial";
  const source = tag(`${label(sources,t.final_source)} · ${t.final_source}`, local ? "warn" : "source");
  const origin = el("div", "byline", el("span","avatar",icon("road")), "养护助手", source,
    el("small", "", `${profiles[t.profile]} · ${number(t.latency_ms/1000,2)} 秒`));
  const checks = el("div", "checks", tag(status, verified ? "verified" : t.receipts.length ? "warn" : "neutral"),
    el("span", "", "草稿 ", el("code", "", t.draft_status)), el("span", "", "证据 ", el("code", "", t.evidence_status)));
  const trace = el("div", "trace", note(`${t.route_kind} · ${t.stop_reason} · 模型请求 ${t.llm_usage.length} 次 · 工具执行 ${t.tool_calls.length} 次`, "fine"));
  if (t.proposed_route && t.proposed_route !== "none")
    trace.append(note(`模型提议 ${t.proposed_route} → 最终路由 ${t.route_kind}`, "fine"));
  if (t.direct_answer_outcome && t.direct_answer_outcome !== "not_requested") {
    const reason = t.direct_answer_reason === "none" ? "" : " · " + label(directReasons, t.direct_answer_reason);
    trace.append(note("模型直答 · " + label(outcomes, t.direct_answer_outcome) + reason, "fine"));
  }
  if (t.capability_topics?.length)
    trace.append(note("识别到的提问 · " + t.capability_topics.map(k => label(topics,k)).join("、"), "fine"));
  if (t.local_fact_topics?.length)
    trace.append(note("本地提供的资料 · " + t.local_fact_topics.map(k => label(topics,k)).join("、"), "fine"));
  if (t.claims.length) trace.append(table(["回执","字段路径","声明值","执行方式"], t.claims.map(c =>
    [reference(t, c.receipt_id), c.result_path, fmt(c.value) + (c.unit || ""), c.execution_mode])));
  for (const r of t.receipts) trace.append(el("div", "receipt", reference(t,r.receipt_id), label(tools,r.tool_name),
    badges(r), el("small", "", number(r.elapsed_ms) + " ms")), note(r.summary, "fine"));
  if (!t.receipts.length) trace.append(note("本轮没有工程回执，不能据此确认工程事实。", "fine"));
  if (t.tool_calls.length) trace.append(details("调用参数",t.tool_calls));
  if (t.llm_usage.length) trace.append(details("模型用量", t.llm_usage));
  trace.append(details("分阶段耗时 / ms", t.stage_latencies_ms));
  if (t.proposal_vs_actual_diff.length) trace.append(details("提议与实际动作差异", t.proposal_vs_actual_diff));
  if (t.invalidated.length || t.reused.length) trace.append(details("重算与复用", {invalidated:t.invalidated, reused:t.reused}));
  trace.append(note("答复相关性尚未经独立评估。", "fine"));
  const timeline = disclosure(`证据与声明 · ${t.receipts.length} 份回执，${t.claims.length} 项声明`, trace);
  timeline.className = "timeline";
  const article = el("article", "answer", origin, prose(t), checks);
  if (t.execution_batches?.length && t.tool_calls.length > 1)
    article.insertBefore(note("执行顺序 · " + t.execution_batches.map(batch =>
      batch.map(k => label(tools,k)).join(" + ")).join(" → "), "fine"), checks);
  if (t.draft_rejections.length || t.repair_outcome !== "not_needed") {
    const codes = t.draft_rejections.map(code => `${label(reasons,code)} (${code})`);
    article.append(note([`修复结果 ${t.repair_outcome} · 模型修复 ${t.repair_attempts} 次`, ...codes].join(" · "), "diagnostic"));
  }
  for (const text of new Set([...t.verification.errors, ...t.verification.warnings, ...t.diagnostics]))
    article.append(note(text, "fine"));
  article.append(timeline);
  if (t.active_tab_hint && (t.receipts.length || t.delivery)) {
    article.append(button(t.delivery ? "预览报告与台账" : "在研究工作台查看", () => {
      if (t.latest_plan_id) state.plan = t.latest_plan_id;
      syncContext(t);
      return openTab(t.active_tab_hint);
    }, "link", "arrow"));
  }
  return [el("div", "user", t.message), article];
}
function renderFeed() {
  const feed = $("feed");
  feed.replaceChildren(...(state.turns.length ? state.turns.flatMap(renderTurn) : [welcome()]));
  feed.scrollTop = state.turns.length ? feed.scrollHeight : 0;
}
function syncContext(t) {
  state.tab = t.active_tab_hint || state.tab;
  const forecast = t.receipts.find(r => r.result.v3_2_preview || r.result.rapid_decay?.length) ||
    t.receipts.find(r => r.result.annual?.length || r.result.forecasts?.length || r.result.envelope?.length);
  const preview = forecast?.result.v3_2_preview;
  const first = forecast?.result.rapid_decay?.[0];
  const unit = preview || first || forecast?.result.annual?.[0] || forecast?.result.forecasts?.[0];
  if (unit) {
    state.segment = unit.segment_id;
    state.route = unit.route_id || state.meta.route_ids.find(r => state.segment.startsWith(r + "_")) || state.route;
  } else if (state.constraints.route_ids.length === 1) {
    state.route = state.constraints.route_ids[0];
    state.segment = state.constraints.segment_ids[0];
  }
  if (forecast) {
    const scenario = first?.scenario || preview?.scenario || forecast.result.envelope?.[0]?.scenario || forecast.params?.scenario;
    const intervention = preview?.intervention;
    Object.assign(state, {scenario:Object.hasOwn(growthScenarios,scenario) ? scenario : "medium",
      treatment:intervention?.treatment_id, year:intervention?.treatment_year, timing:intervention?.requested_timing});
  }
  for (const r of t.receipts) {
    if (r.tool_name === "inspect_engineering_ledger") {
      state.plan = r.result.plan_id;
      state.ledger = r.result.ledger.slice(0,2);
    }
    if (r.tool_name === "compare_portfolio_plans") state.compare = [r.result.plan_a, r.result.plan_b];
    if (r.tool_name === "compute_smaa_ranking") {
      state.rankRoute = r.params.route_ids?.length === 1 ? r.params.route_ids[0] : "";
      state.weight = r.params.weight_regime;
      state.topK = r.params.top_k;
    }
    if (r.tool_name === "optimize_combinatorial_voi") {
      state.voi = r.result;
      state.voiBudget = r.params.budget_yuan / 10000;
      state.voiRoute = r.params.route_ids?.length === 1 ? r.params.route_ids[0] : "";
    }
  }
}
async function send(message) {
  if (busy || !state.sid || !message.trim()) return;
  const s = state, profile = $("profile").value;
  const mode = capabilities.profiles[profile].mode || "live";
  setBusy(true);
  sidebar(false);
  showView("dialogue");
  $("message").value = "";
  $("message").style.height = "";
  $("feed").querySelector(".welcome")?.remove();
  $("feed").append(el("div", "user", message), loading("正在准备回答…"));
  $("feed").scrollTop = $("feed").scrollHeight;
  try {
    const t = await api(sessionURL("/chat"), {message, profile, mode});
    if (state !== s) return;
    s.turns.push(t);
    s.latest = t.latest_plan_id;
    if (t.invalidated.length || t.plan_events.length) s.edits = s.solveResult = null;
    s.constraints = t.constraints;
    if (t.plan_events.length) {
      s.plan = s.latest;
      s.ledger = "01";
      s.compare = null;
      s.catalog = await view("plans");
    }
    syncContext(t);
    constraints();
    ++revision;
    $("bench").replaceChildren();
  } catch (error) {
    $("message").value = message;
    toast(error.message);
  } finally {
    renderFeed();
    setBusy(false);
    $("message").focus();
    health().catch(e => toast(e.message));
  }
}

function unitLink(id) { return button(id, () => inspect(id), "link"); }
function importedValue(key, value) {
  if (value == null) return "—";
  if (["start_m","end_m","segment_length_m"].includes(key)) return number(value,3) + " 米";
  if (key === "highway_grade") return label({expressway:"高速公路",class_1:"一级公路",class_2:"二级公路",class_3:"三级公路",class_4:"四级公路"},value);
  if (key === "pavement_type") return label({asphalt:"沥青路面",cement:"水泥混凝土路面"},value);
  if (key === "structure_category") return label({subgrade:"路基",bridge:"桥梁",tunnel:"隧道"},value);
  if (typeof value === "boolean") return value ? "是" : "否";
  return value;
}
const regions = {POS_FULL:"条件满足", POS_L1:"可备选", NEG:"硬条件不符", BND_L1_MISSING:"待补资料", BND_ADVISORY:"建议偏离", POS_PRETREAT:"需预处治"};
function matrix(rules) {
  if (!rules.decisions.length) return note(rules.notice || "暂无可用的筛查记录。");
  return el("div", "", badges(rules), table(["工法","L1 初筛","信念下界 – 似然上界","L2 核验","L3 设计"],
    rules.decisions.map(d => [methodName(d.treatment_id), label(regions,d.region),
      `${number(d.Bel_hard,3)} – ${number(d.Pl_hard,3)}`,
      d.region === "NEG" ? "—" : d.l2_verified ? "已核验" : `待核 ${d.l2_missing.length} 项`,
      d.region === "NEG" ? "—" : d.l3_missing?.length ? `缺 ${d.l3_missing.length} 项` : "设计复核"])),
    details("最小补测字段与适用性依据", {待核:rules.min_verification_set, 逐工法:rules.decisions}));
}
async function inspect(id) {
  const s = state;
  const pending = loading("正在读取单元资料…");
  drawer("单元详情", pending);
  try {
    const u = await view("unit/"+enc(id), {plan_id:s.plan});
    if (state !== s || !pending.isConnected || !$("drawer").open) return;
    const f = u.facts, row = f.units[0];
    drawer("单元详情", el("b", "", id), button("定位到路段图", () => {
      $("drawer").close();
      s.route = row.route_id;
      s.segment = id;
      return openTab("forecast");
    }, "link","pin"), panel("database","工程事实", badges(f),
      Object.keys(s.catalog.import_labels || {}).length > 0 && disclosure("导入字段与原表资料",
        table(["中文字段","检测值或原表记录"],Object.entries(s.catalog.import_labels).map(([key,name])=>[name,importedValue(key,row[key])]))),
      details("单元与来源", f.units),
      ...Object.entries({historical_metrics:"历年检测", distress_items:"病害明细", structures:"结构", traffic:"交通",
        maintenance_records:"养护标注", conflicts:"冲突记录"}).map(([key,title]) => details(`${title} · ${f[key].length} 条`, f[key]))),
      panel("book","规范适用性",matrix(u.rules)), panel("chart","预测与排序", annual(u.forecast), details("SMAA-2 排序", u.smaa)),
      panel("route","方案与补测", note(u.portfolio.assigned ? `${u.portfolio.plan_id} · ${u.portfolio.assignment.treatment_name}` : "当前方案未安排处治。"),
        details("建议检测包与工单", u.voi)));
  } catch (e) { if (pending.isConnected) pending.replaceWith(note(e.message, "error")); }
}
function stake(m) {
  return m == null ? "桩号未提供" : `K${Math.floor(m/1000)}+${String(+(m%1000).toFixed(2)).padStart(3,"0")}`;
}
function extent(u) {
  return u.start_m == null || u.end_m == null ? u.segment_id : `${stake(u.start_m)} – ${stake(u.end_m)}`;
}
const teal = "#067d68", amber = "#b66424", blue = "#3983a4";
function chart(height, title) {
  return svgNode("svg", {class:"chart", viewBox:`0 0 630 ${height}`, role:"img", "aria-label":title});
}
const scale = (lo, hi, left, right) => v => left + (right-left)*(v-lo)/(hi-lo || 1);
const txt = (x,y,v,anchor="middle") => svgNode("text",{x,y,"text-anchor":anchor},v);
function grid(svg, lo, hi, y) {
  for (let i=0; i<=3; ++i) {
    const n = lo + i*(hi-lo)/3;
    svg.append(svgNode("line",{x1:58, x2:610, y1:y(n), y2:y(n), class:"gridline"}),txt(50, y(n)+4, number(n,1),"end"));
  }
}
function legend(entries) {
  return el("div", "legend", entries.map(([title, color]) => {
    const mark = el("i", "key");
    mark.style.setProperty("--color", color);
    return el("span", "", mark, title);
  }));
}
function stripChart(s, units, index) {
  const geometry = units.every(u => u.start_m != null && u.end_m != null);
  const x = scale(geometry ? units[0].start_m : 0, geometry ? Math.max(...units.map(u=>u.end_m)) : units.length, 58,610);
  const lo = Math.max(0, Math.min(80, Math.floor(Math.min(...units.map(u => u.pci_standard_t))/10)*10));
  const y = scale(lo,100,104,14), svg = chart(148,"路段实测 PCI、桥隧和处治分布");
  grid(svg,lo,100,y);
  const move = i => {
    if (!units[i]) return;
    s.segment = units[i].segment_id;
    openTab(s.tab,false);
  };
  units.forEach((u,i) => {
    const start = x(geometry ? u.start_m : i), end = x(geometry ? u.end_m : i+1), width = Math.max(.25,end-start-.2);
    const score = u.pci_standard_t;
    const bar = (top,height,fill) => svgNode("rect",{x:start,y:top,width,height,fill});
    svg.append(bar(y(score), Math.max(1,104-y(score)), score<90 ? amber : score<95 ? "#76b59e" : teal),
      bar(109,5,["bridge","tunnel"].includes(u.structure_category) ? blue : "#e0e9e6"));
    if (u.treatment_id) svg.append(bar(117,4,"#865a9d"));
    if (u.safety_recheck) svg.append(svgNode("path",{d:`M${(start+end)/2} 2l-2 6h4z`,fill:"#b74532"}));
    if (i===index) svg.append(svgNode("line",{x1:start+width/2,x2:start+width/2,y1:9,y2:123,stroke:"#14382e","stroke-width":2}));
    const hit = bar(0,123,"transparent");
    hit.dataset.index = i;
    hit.append(svgNode("title",{},`${extent(u)} · PCI ${number(score,2)}`));
    hit.onclick = () => move(i);
    svg.append(hit);
  });
  const last = units.at(-1);
  svg.append(txt(58,140,geometry ? stake(units[0].start_m) : "首单元","start"), txt(610,140,geometry ? stake(last.end_m) : "末单元","end"));
  const box = el("div", "", svg, legend([["PCI ≥ 95",teal], ["90 – 95","#76b59e"], ["低于 90",amber],["桥隧",blue],["处治","#865a9d"],["安全复核","#b74532"]]));
  box.id = "strip";
  box.tabIndex = 0;
  box.onkeydown = e => {
    if (e.key === "Enter") inspect(s.segment);
    if (["ArrowLeft","ArrowRight"].includes(e.key)) {
      e.preventDefault();
      move(index + (e.key === "ArrowLeft" ? -1 : 1));
    }
  };
  return box;
}

function annual(data) {
  const a = data.annual?.[0];
  if (!a) return note(data.notice || "暂无年度预测。");
  const rows = data.envelope || [];
  return el("div", "", badges(data), metrics([[`${a.as_of_year} 实测 PCI`, number(a.pci_standard_t,2)],
    [`${a.target_year} 中位数`, number(a.pci_standard_q50,2)], ["共形区间", `${number(a.pci_standard_conformal_lo,2)} – ${number(a.pci_standard_conformal_hi,2)}`],
    [`低于 ${a.tau_crit} 的概率`, percent(a.pci_standard_prob_lt_threshold_cdf)]]),
    a.input_mode === "pci_fallback" && note("辅助指标不全，仅提供 PCI 预测，PQI 留空。"),
    a.ood_warning_level && a.ood_warning_level !== "NORMAL" && note(`外推风险 · ${a.ood_warning_level}，需结合本地检测复核。`,"diagnostic"),
    rows.length ? disclosure(`五年规划情景 · ${label(growthScenarios,rows[0].scenario)}（年交通增长率 ${percent(rows[0].traffic_growth)}）`, table(["年份","PCI 期望值","敏感性范围","预警概率"], rows.map(r =>
      [r.target_year,number(r.pci_stabilized_ipcw,2),`${number(r.pci_min,2)} – ${number(r.pci_max,2)}`,percent(r.risk_stabilized_ipcw)])),
      note("不同删失处理方法形成敏感性范围。每年的期望值与年度预测中位数独立计算。","fine")) : note(data.notice || "仅有次年预测。","fine"),
    details("年度分位数和预测口径",a));
}
function trajectory(data, observation) {
  const nat = data.natural_path, iv = data.intervention;
  const alt = iv?.applied_rho != null ? iv.selected_path : null;
  const years = [data.as_of_year,...nat.map(r=>r.target_year)];
  const lines = [["无养护潜态 PCI",teal,[data.x0_mean,...nat.map(r=>r.x_mean)]]];
  if (alt) lines.push(["指定养护潜态 PCI",amber,[data.x0_mean,...alt.map(r=>r.x_mean)]]);
  const band = [[data.x0_q05,data.x0_q95],...nat.map(r=>[r.x_q05,r.x_q95])];
  const obs = (alt || nat).map(r=>[r.y_q05,r.y_q95]);
  const values = [data.y0,...lines.flatMap(row=>row[2]),...band.flat(),...(observation ? obs.flat() : [])].filter(v=>v!=null);
  const lo = Math.max(0, Math.floor(Math.min(...values)-1)), hi = Math.min(100,Math.ceil(Math.max(...values)+1));
  const x = scale(0,nat.length,70,590), y = scale(lo,hi,161,16);
  const svg = chart(196,"潜在 PCI 预测与实测波动范围");
  grid(svg,lo,hi,y);
  function shade(bounds, offset, fill) {
    const edge = k => bounds.map((b,i)=>`${x(i+offset)},${y(b[k])}`);
    svg.append(svgNode("polygon",{points:[...edge(0),...edge(1).reverse()].join(" "),fill,opacity:.6}));
  }
  if (observation) shade(obs,1,"#d7e7f3");
  shade(band,0,"#bde5d6");
  for (const [,color,series] of lines) {
    const points = series.map((v,i)=>`${x(i)},${y(v)}`).join(" ");
    svg.append(svgNode("polyline",{points,stroke:color,"stroke-width":2.5,fill:"none"}));
    series.forEach((v,i) => {
      const dot = svgNode("circle",{cx:x(i),cy:y(v),r:4,fill:color,stroke:"white"});
      dot.append(svgNode("title",{},`${years[i]} · ${number(v,2)}`));
      svg.append(dot);
    });
  }
  years.forEach((year,i)=>svg.append(txt(x(i),185,year)));
  svg.append(svgNode("circle",{cx:x(0),cy:y(data.y0),r:3.5,fill:"#21372d"}));
  return el("div","",legend([...lines,["实测 PCI","#21372d"],["无养护潜态 P05–P95","#bde5d6"],
    ...(observation ? [["预计检测 P05–P95","#d7e7f3"]] : [])]),svg);
}
function diagnostic(s, d) {
  if (d.status !== "ok") return note(d.notice);
  const iv = d.intervention, applied = iv?.applied_rho != null, nat = d.natural_path;
  const end = nat.at(-1);
  const update = (key, value) => { s[key] = value; openTab("forecast",false); };
  const tests = [["","无养护"], ...d.treatment_catalog.map(c=>[c.treatment_id,`${c.name} · ${c.n_projects} 项工程`])];
  const settings = el("div","v32-controls",
    select("v32-scenario","交通增长情景",Object.entries(growthScenarios),d.scenario,v=>update("scenario",v)),
    select("v32-treatment","指定养护工法",tests,s.treatment || "",v=>update("treatment",v)),
    select("v32-year","施工年份",nat.map(r=>[r.target_year,r.target_year+" 年"]),s.year || 2027,v=>update("year",v)),
    select("v32-timing","施工时序",[["pre_inspection","当年检测前"],["post_inspection","当年检测后"]],s.timing,v=>update("timing",v)));
  settings.querySelectorAll("#v32-year,#v32-timing").forEach(input=>input.disabled=!s.treatment);
  const plot = el("div","",trajectory(d,s.showObs !== false));
  const toggle = Object.assign(el("input"),{type:"checkbox",checked:s.showObs !== false,id:"v32-show-obs"});
  toggle.onchange = () => { s.showObs = toggle.checked; plot.replaceChildren(trajectory(d,s.showObs)); };
  const rows = nat.map((r,i) => {
    const selected = applied ? iv.selected_path[i] : r;
    return [r.target_year, number(r.x_mean,2), applied ? number(selected.x_mean,2) : "—",
      `${number(selected.y_mean,2)} (${number(selected.y_q05,1)} – ${number(selected.y_q95,1)})`, percent(selected.y_risk)];
  });
  return panel("chart","潜在 PCI 与养护情景",badges(d),settings,
    metrics([[`${d.as_of_year} 实测`,number(d.y0,2)],["潜态初值",number(d.x0_mean,2)],
      [`${end.target_year} 无养护潜态`,number(end.x_mean,2)],["无养护潜态风险",percent(end.x_risk)]]),
    plot,el("label","v32-toggle",toggle,"显示预计检测范围（P05–P95）"),
    iv && note(applied ? `参考恢复率 ρ = ${number(iv.applied_rho,3)}，自 ${iv.effective_year} 年生效。观测关联不能证明因果效果。` :
      "独立工程证据不足，保留自然衰减轨迹，未估计恢复率。", applied ? "scenario-note" : "diagnostic"),
    applied && iv.in_support === false && note("施工前预测 PCI 位于本地支持范围之外，请核对外推风险。","diagnostic"),
    note(`独立 PCI 诊断 · 交通年增长 ${percent(d.traffic_growth)}。${d.observation_layer_note}`,"caption-line"),
    table(["年份","无养护潜态","指定养护潜态","预计检测及范围","检测风险"],rows),
    details("历年检测与养护标注", d.evidence), iv && details("情景假设与支持范围",iv));
}
function orders(v) {
  if (v.notice) return note(v.notice);
  const missing = Object.keys(v.l1_missing_by_field || {}).map(k => k.split("_")[0].toUpperCase()).join("、");
  return el("div","", metrics([["检测支出",wan(v.spent_yuan)],["覆盖单元",number(v.tested_units)],["不确定度降幅",number(v.delta_U_hard,2)]]),
    v.omitted_units > 0 && note(`${v.omitted_units} 个单元缺少关键字段，未纳入组包。`,"diagnostic"),
    v.l1_inspection_count > 0 && note(`L1 五指标补检另有 ${v.l1_inspection_count} 个单元${missing ? "，待补 " + missing : ""}。费用待核，未计入 L2 工法检测包。`,"diagnostic"),
    v.l1_inspection_count > 0 && details("五指标补检单元与分流队列",{
      队列数量:v.l1_queue_counts, 各指标缺测单元:v.l1_missing_by_field, 单元分流:v.l1_inspections}),
    table(["预算","支出","不确定度降幅","边际收益"], v.marginal_curve.map(p=>[wan(p.budget_yuan),wan(p.spent_yuan),number(p.delta_U_hard,2),number(p.marginal_objective,2)])),
    v.workorders.length ? table(["单元","检测包","含进场费 / 元"],v.workorders.map(o=>[unitLink(o.segment_id),o.package_id,
      number(o.unit_cost_yuan+o.mobilisation_cost_yuan,2)])) : note("当前预算与范围内没有入选检测包。"));
}
function voiPanel(s) {
  const result = el("div","", s.voi ? orders(s.voi) : note("按路线共享进场费。单价与通过率均为研究情景。","fine"));
  const submit = el("button","primary","计算补测组合");
  const form = el("form","",select("voi-route","补测范围",[["","全网"],...routes()],s.voiRoute ?? s.route),
    input("budget","检测预算 / 万元",s.voiBudget ?? 5,{min:0,required:true}),submit);
  form.id = "voi-form";
  form.onsubmit = async e => {
    e.preventDefault();
    s.voiRoute = $("voi-route").value;
    s.voiBudget = +form.elements.budget.value;
    submit.disabled = true;
    result.replaceChildren(loading("正在求解补测组合…"));
    try {
      const data = await view("voi",{budget_yuan:Math.round(s.voiBudget*1e6)/100, route_ids:s.voiRoute, refresh:true});
      if (result.isConnected) { s.voi = data; result.replaceChildren(orders(data)); }
    } catch (err) { result.replaceChildren(note(err.message,"error")); }
    finally { submit.disabled = false; }
  };
  return panel("filter","VoI 补测组合优化",form,result);
}
function clauses(s) {
  const t = s.turns.at(-1);
  const r = t?.receipts.find(r=>r.tool_name==="search_domain_knowledge");
  if (!r) return [];
  const cards = r.result.cards;
  return [panel("book","本轮规范依据",badges(r), ...cards.map(c=>disclosure(`《${c.standard}》 ${c.clause_number || ""}`,
    note(c.text,"excerpt"),note(c.source_locator,"fine"))), !cards.length && note("本轮未找到可引用的直接规范依据。"),
    button("查看检索回执",()=>openReceipt(r),"link"))];
}
function forecastViews(s) {
  const scenario = s.scenario || "medium";
  return Promise.all([view("forecast",{route_id:s.route, segment_id:s.segment, scenario}),
    s.meta.project_id === ROAD ? view("forecast_v3_2",{segment_id:s.segment, scenario,
      treatment_id:s.treatment, treatment_year:s.treatment ? s.year || 2027 : null, timing:s.timing || "pre_inspection"})
      .catch(e=>({notice:e.message})) : null]);
}

async function corridorTab(s, version) {
  const forecast = s.tab === "forecast";
  if (!s.strip || s.strip.route_id !== s.route || s.strip.plan_id !== s.plan) {
    const strip = await view("strip_map",{route_id:s.route, plan_id:s.plan});
    if (version !== revision) return;
    s.strip = strip;
  }
  const {corridors,units,notice} = s.strip;
  const picked = units.find(u=>u.segment_id===s.segment);
  const dirs = [...new Set(corridors.map(c=>c.direction))];
  s.direction = picked?.direction ?? (dirs.includes(s.direction) ? s.direction : dirs[0]);
  const lanes = corridors.filter(c=>c.direction===s.direction).map(c=>c.lane);
  s.lane = picked?.lane ?? (lanes.includes(s.lane) ? s.lane : lanes[0]);
  const shown = units.filter(u=>u.direction===s.direction && u.lane===s.lane);
  const u = picked || shown.find(u=>u.treatment_id) || shown[Math.floor(shown.length/2)];
  const change = (k,v) => { s[k] = v || null; s.segment = null; openTab(s.tab,false); };
  const controls = el("div","grid filters",
    select("route","路线",routes(),s.route,v=>change("route",v)),
    select("direction","方向",dirs.map(d=>[d??"",label({UP:"上行",DOWN:"下行"},d) || "未提供"]),s.direction,v=>change("direction",v)),
    select("lane","车道",lanes.map(l=>[l??"",l ? l+" 车道" : "未提供"]),s.lane,v=>change("lane",v)));
  const top = panel("route",forecast ? "线性路段图" : "工法适用性",controls);
  $("bench").replaceChildren(...(forecast ? [] : clauses(s)), top);
  if (!u) { top.append(note(notice || "当前范围没有可显示的单元。")); return; }
  s.segment = u.segment_id;
  const i = shown.indexOf(u);
  const move = (title, step) => {
    const b = button(title,()=>changeUnit(shown[i+step].segment_id));
    b.disabled = !shown[i+step];
    return b;
  };
  function changeUnit(sid) { s.segment = sid; openTab(s.tab,false); }
  if (forecast) top.append(stripChart(s,shown,i), note(`${shown.length} 个单元 · ${notice || "点击图中单元切换，空白区间未覆盖。"}`,"caption-line"));
  top.append(el("div","unit-band",el("div","",el("b","",extent(u)),el("small","",
    [`PCI ${number(u.pci_standard_t,2)}`,u.treatment_name,u.safety_recheck && "安全复核"].filter(Boolean).join(" · "))),
    move("上一单元",-1),move("下一单元",1),button("单元详情",()=>inspect(u.segment_id),"","arrow")));
  const waiting = loading(forecast ? "正在读取预测分布与情景轨迹…" : "正在复核规范与待测字段…");
  $("bench").append(waiting);
  if (!forecast) {
    $("bench").append(voiPanel(s));
    const unit = await view("unit/"+enc(s.segment),{plan_id:s.plan});
    if (version === revision) waiting.replaceWith(panel("book","工法筛查与补测依据",matrix(unit.rules)));
    return;
  }
  const [data, preview] = await forecastViews(s);
  if (version !== revision) return;
  const output = [panel("chart","次年路况预测",annual(data))];
  if (preview) output.unshift(diagnostic(s,preview));
  waiting.replaceWith(...output);
}

const weights = [["W_ordinal","序权"],["W_uniform","均匀权重"],["W_interval","区间权重"]];
function checks(name, title, entries, chosen) {
  return el("fieldset","",el("legend","",title),el("div","choices",entries.map(([id,text])=>el("label","",
    Object.assign(el("input"),{type:"checkbox",name,value:id,checked:chosen?.includes(id) || false}), text))));
}
function solvePanel(s) {
  const c = {...s.constraints,...s.edits};
  const budget = c.budget_yuan != null ? c.budget_yuan/10000 : s.meta.project_id===ROAD ? 473 : null;
  const fields = Object.entries(s.catalog.treatments).filter(([id])=>s.catalog.priced_treatments.includes(id) || c.excluded_treatments.includes(id));
  const submit = Object.assign(el("button","primary",icon("filter"),"实时求解连片方案"),{type:"submit"});
  const controls = el("div","grid",
    select("safety_policy","安全策略",[["mandatory_preempt","安全优先"],["unconstrained_tradeoff","自由权衡"]],c.safety_policy),
    select("weight_regime","求解权重",weights,c.weight_regime),
    input("route_equity_cap","单路线预算占比上限",c.route_equity_cap,{min:.0001,max:1,required:true}),
    input("safety_budget_cap_ratio","安全预留占比上限",c.safety_budget_cap_ratio,{min:0,max:1,required:true}),
    input("min_length_override_m","最小施工长度 / m",c.min_length_override_m,{min:0,placeholder:"按工法默认值"}),
    input("bel_eff_threshold","Bel_eff 下限",c.bel_eff_threshold,{min:0,max:1,required:true}));
  const form = el("form","",
    el("div","grid",input("budget","路面预算 / 万元",budget,{min:.000001,required:true,placeholder:"请输入预算"}),
      select("cost_basis","参考价口径",[["hi","上限价"],["mid","中位价"],["lo","下限价"]],c.cost_basis)),
    checks("route_ids","计算路线 · 未勾选时覆盖全网",routes(),c.route_ids),
    c.segment_ids.length ? checks("segment_ids","当前限定单元 · 取消勾选可解除限定",c.segment_ids.map(id=>[id,id]),c.segment_ids) : null,
    checks("excluded_treatments","排除工法",fields,c.excluded_treatments),
    el("div","grid",select("gap_mode","连片方式",[["allow_gap_bridging","允许过渡单元"],["pure_candidates","仅候选单元"]],c.gap_mode),
      input("skid_priority_tilt","抗滑权重增量",c.skid_priority_tilt,{min:0,step:.05,required:true})),
    disclosure("安全策略、路线限额与施工长度",controls),submit);
  form.id = "solve";
  const result = el("div");
  result.id = "solve-result";
  form.oninput = e => {
    const f = e.target;
    s.edits ??= {};
    if (f.name === "budget") s.edits.budget_yuan = f.value ? Math.round(+f.value*1e6)/100 : null;
    else if (f.type === "checkbox") s.edits[f.name] = new FormData(form).getAll(f.name);
    else s.edits[f.name] = f.type === "number" ? f.value === "" ? null : +f.value : f.value;
  };
  form.onsubmit = async e => {
    e.preventDefault();
    if (busy) return;
    const body = {...s.edits,budget_yuan:Math.round(+form.elements.budget.value*1e6)/100};
    controlsBusy(true);
    result.replaceChildren(loading("正在求解并核验施工段和预算…"));
    try {
      const r = await api(projectURL("solve_portfolio",{session_id:s.sid}),body);
      if (!r.result.plan_id) {
        result.replaceChildren(note(r.summary,"diagnostic"),details("求解诊断与建议",r.result));
        return;
      }
      s.plan = s.latest = r.result.plan_id;
      s.ledger = "01";
      s.edits = s.compare = null;
      const [catalog,history] = await Promise.all([view("plans"),api(sessionURL())]);
      s.catalog = catalog;
      s.constraints = history.constraints;
      constraints();
      s.solveResult = r;
      toast(r.summary);
      await openTab("optimization",false);
    } catch (err) { result.replaceChildren(note(err.message,"error")); }
    finally { controlsBusy(false); }
  };
  function controlsBusy(locked) {
    form.inert = locked;
    $("tabs").inert = locked;
    document.querySelector("[data-view=dialogue]").disabled = locked;
    setBusy(locked);
  }
  if (s.solveResult && s.solveResult.result.plan_id === s.plan) {
    result.append(badges(s.solveResult),note(s.solveResult.summary));
    const gaps = s.solveResult.result.input_gaps;
    if (gaps && Object.keys(gaps).length) result.append(details("未齐字段与涉及单元",gaps));
  }
  return panel("filter","连片方案试算",form,result);
}
function pareto(s, data) {
  if (!data.points.length) return note(data.notice);
  const key = s.axis || "net_benefit_m2", points = data.points.filter(p=>p[key]!=null);
  const header = select("axis","效益指标",[["net_benefit_m2","情景净效益 / m²"],["delta_risk_m2","风险覆盖 / m²"]],key,
    v=>{ s.axis = v; container.replaceWith(pareto(s,data)); });
  const container = el("div","",header);
  if (!points.length) { container.append(note("当前口径没有可用指标。")); return container; }
  const max = Math.max(...points.map(p=>p.budget_yuan));
  const values = points.map(p=>p[key]);
  const low = Math.min(0,...values), high = Math.max(1,...values)*1.1;
  const x = scale(0,max,64,600), y = scale(low,high,154,12);
  const plot = chart(186,"施工方案的预算与效益分布");
  grid(plot,low,high,y);
  for (let i=0; i<=4; ++i) plot.append(txt(x(max*i/4),177,number(max*i/40000,1)));
  for (const [gap,color] of [["allow_gap_bridging",teal],["pure_candidates",blue]]) {
    const line = points.filter(p=>p.plan_id==="archived" && p.gap_mode===gap).sort((a,b)=>a.budget_yuan-b.budget_yuan);
    if (line.length) plot.append(svgNode("polyline",{points:line.map(p=>`${x(p.budget_yuan)},${y(p[key])}`).join(" "),fill:"none",stroke:color,"stroke-width":2}));
  }
  for (const p of points) {
    const saved = p.plan_id !== "archived";
    const dot = svgNode("circle",{cx:x(p.budget_yuan),cy:y(p[key]),r:saved ? 6 : 4,fill:saved ? amber : p.gap_mode==="pure_candidates" ? blue : teal,stroke:"white"});
    dot.append(svgNode("title",{},`${p.plan_id} · ${wan(p.budget_yuan)} · ${number(p[key],2)} m²`));
    plot.append(dot);
  }
  container.append(plot,legend([...(s.catalog.archived_available ? [["归档 · 允许过渡",teal],["归档 · 纯候选",blue]] : []),["实算方案",amber]]),
    note("横轴为预算上限（万元），纵轴为所选效益指标。","fine"),
    disclosure("逐项核对方案点",table(["来源","预算","支出","净效益","风险覆盖"],data.points.map(p=>[
      p.plan_id,wan(p.budget_yuan),wan(p.spend_yuan),number(p.net_benefit_m2,1),number(p.delta_risk_m2,1)]))));
  return container;
}
function planSelect(id, s, tab) {
  return select(id,"当前查看方案",plans(),s.plan,v=>{ s.plan = v; s.ledger = "01"; openTab(tab,false); });
}
function ranking(s) {
  const target = el("div");
  const filters = el("div","grid filters",select("rank-route","候选范围",[["","全网"],...routes()],s.rankRoute ?? "",refresh),
    select("regime","权重",weights,s.weight || s.constraints.weight_regime,refresh),
    select("top-k","前 K 名",[...new Set([3,5,10,20,50,s.topK || 10])].sort((a,b)=>a-b).map(k=>[k,k]),s.topK || 10,refresh));
  async function refresh() {
    s.rankRoute = $("rank-route").value;
    s.weight = $("regime").value;
    s.topK = +$("top-k").value;
    const waiting = loading("正在计算排名可接受概率…");
    target.replaceChildren(waiting);
    try {
      const r = await view("smaa",{route_id:s.rankRoute,weight_regime:s.weight,top_k:s.topK});
      if (!waiting.isConnected) return;
      if (!r.rankings.length) { waiting.replaceWith(note(r.notice)); return; }
      const indices = Array.from({length:Math.min(10,r.candidate_pool_size)},(_,i)=>i);
      target.replaceChildren(badges(r),note(`${r.candidate_pool_size} 个候选 · ${number(r.samples)} 次抽样 · 种子 ${r.seed}`,"fine"),
        table(["单元","期望名次","期望 MRI","进入前 K 概率","稳定性"],r.rankings.map(row=>[
          unitLink(row.segment_id),number(row.expected_rank,2),number(row.expected_mri,2),percent(row.p_top_k),
          label({STABLE:"稳定",CONTESTED:"有争议",DEFER:"暂缓"},row.stability)])),
        disclosure("逐名次可接受概率",table(["单元",...indices.map(i=>`第 ${i+1} 名`)],
          r.rankings.map(row=>[unitLink(row.segment_id),...indices.map(i=>percent(row.rank_acceptability[i]))]))),
        disclosure(`争议单元 · ${r.contested_units.length} 个`,el("div","flex",r.contested_units.map(unitLink))));
    } catch (e) { waiting.replaceWith(note(e.message,"error")); }
  }
  $("bench").append(panel("stack","SMAA-2 优先排序",filters,target));
  refresh();
}
async function optimizationTab(s, version) {
  const plot = loading("读取方案点…"), sections = loading("读取施工段…");
  $("bench").replaceChildren(solvePanel(s),panel("chart","预算与效益 · Pareto",plot),
    panel("route","连片施工段",s.plan && planSelect("section-plan",s,"optimization"),sections));
  ranking(s);
  const [data, ledger] = await Promise.all([view("pareto"), s.plan ? view("ledgers/01",{plan_id:s.plan,limit:1000}) : null]);
  if (revision !== version) return;
  plot.replaceWith(pareto(s,data));
  if (!ledger) { sections.replaceWith(note("试算成功后可查看连续施工段。")); return; }
  const plan = s.catalog.plans.find(p=>p.plan_id===s.plan);
  sections.replaceWith(badges(plan || ledger),
    plan ? metrics([["路面支出",wan(plan.spend_yuan)],["预算结余",wan(plan.budget_yuan-plan.spend_yuan)],["安全覆盖",plan.safety_covered]]) :
      note(`共 ${ledger.row_count} 个施工段`,"fine"),
    table(["编号","路线 / 车道","桩号","工法","长度 / m","支出 / 元"], ledger.rows.map(o=>[
      o.section_id,`${routeName(o.route_id)} · ${o.lane}`,o.station_range,o.treatment_name,number(o.length_m,1),number(o.total_cost_yuan,2)])),
    button("查看完整台账",()=>openTab("ledgers"),"link","book"));
}
async function compareTab(s, version) {
  const opts = plans();
  if (opts.length < 2) {
    $("bench").replaceChildren(panel("split","还需要一个对照方案",note("请保存两版方案，或选择归档方案与实算方案进行对比。"),
      button("前往试算",()=>openTab("optimization"),"link","arrow")));
    return;
  }
  const [a,b] = s.compare || [opts.at(-2)[0],opts.at(-1)[0]];
  const change = () => { s.compare = [$("plan-a").value,$("plan-b").value]; openTab("compare",false); };
  const diff = el("div","",loading("正在匹配单元与施工范围…"));
  $("bench").replaceChildren(panel("split","多方案对比",el("div","grid",
    select("plan-a","方案 A",opts,a,change),select("plan-b","方案 B",opts,b,change)),diff));
  if (a===b) { diff.replaceChildren(note("请选择两个不同的方案。")); return; }
  const d = await view("plans/compare",{plan_a:a,plan_b:b});
  if (version !== revision) return;
  const keys = [["路面支出 / 元","cost_yuan"],["风险覆盖 / m²","risk_m2"],["安全覆盖 / 个","safety_covered"],["施工段 / 段","sections"]];
  const cancellations = {previous_method_excluded:"原工法受限", no_feasible_contiguous_window:"缺连续施工窗口",
    no_eligible_ordinary_option:"无可用普通工法", outside_segment_scope:"超出单元范围",
    not_selected_under_current_budget_and_constraints:"当前预算和约束下未入选"};
  diff.replaceChildren(badges(d),table(["指标","方案 A","方案 B","变化 B − A"],keys.map(([name,k])=>[
    name,number(d.before[k],2),number(d.after[k],2),number(d.after[k]-d.before[k],2)])),
    metrics([["新增单元",d.added_units.length],["取消单元",d.removed_units.length],["变更工法",d.method_changed_units.length]]),
    disclosure("取消及原因",table(["单元","原因"],d.removed_units.map(id=>[unitLink(id),label(cancellations,d.cancellation_reasons[id])]))),
    disclosure("新增单元",el("div","flex",d.added_units.map(unitLink))),
    disclosure("工法调整",table(["单元","原工法","新工法"],d.method_changed_units.map(o=>[unitLink(o.segment_id),methodName(o.previous),methodName(o.current)]))));
}
function download(title, href) {
  return Object.assign(el("a","btn",icon("download"),title),{href,download:""});
}
async function ledgersTab(s, version) {
  if (!s.plan) {
    $("bench").replaceChildren(panel("book","尚无可交付的方案",note("完成连片试算后，可查阅六张工程台账和年度建议报告。"),
      button("试算方案",()=>openTab("optimization"),"link","arrow")));
    return;
  }
  const data = await view("ledgers",{plan_id:s.plan});
  if (version !== revision) return;
  const preview = el("div"), report = el("div");
  preview.id = "preview";
  report.id = "report-preview";
  const links = data.ledgers.map(item=>{
    const b = button(item.ledger_id + "　" + item.label,()=>showLedger(item.ledger_id));
    b.dataset.ledger = item.ledger_id;
    return el("div","ledger",b,download("下载",projectURL("ledgers/"+item.ledger_id,{plan_id:s.plan,download:1})));
  });
  async function showLedger(id, sheet) {
    s.ledger = id;
    all("[data-ledger]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.ledger===id)));
    const wait = loading("读取台账…");
    preview.replaceChildren(wait);
    try {
      const d = await view("ledgers/"+enc(id),{plan_id:s.plan,limit:50,sheet});
      if (!wait.isConnected) return;
      const rows = d.rows.length ? table(d.columns,d.rows.map(r=>d.columns.map(k=>r[k]))) : note("该台账没有记录。");
      preview.replaceChildren(note(`台账 ${id} · 共 ${d.row_count} 行，预览前 ${d.rows.length} 行。`,"fine"),rows);
      if (d.sheets.length) preview.prepend(select("sheet","工作表",d.sheets.map(k=>[k,k]),d.sheet,v=>showLedger(id,v)));
    } catch (e) { wait.replaceWith(note(e.message,"error")); }
  }
  const url = (format,download) => sessionURL("/export_report",{plan_id:s.plan,format,download});
  async function showReport(format) {
    if (format === "html") {
      report.replaceChildren(Object.assign(el("iframe"), {src:url(format),title:"年度养护建议报告"}));
      return;
    }
    const wait = loading("复核方案台账…");
    report.replaceChildren(wait);
    const res = await fetch(url(format));
    wait.replaceWith(res.ok ? el("pre","",await res.text()) : note((await res.json()).detail,"error"));
  }
  const actions = s.plan === "archived" ? note("归档方案提供原始六表。选择实算方案可生成年度建议。") :
    el("div","flex",button("预览 HTML",()=>showReport("html")),button("预览 Markdown",()=>showReport("md")),
      download(".md",url("md",1)),download(".html",url("html",1)));
  $("bench").replaceChildren(panel("book","工程台账",planSelect("ledger-plan",s,"ledgers"),...links,preview),
    panel("stack","年度养护建议报告",actions,report));
  await showLedger(s.ledger || "01");
}

async function openTab(tab, reset = true) {
  const s = state, version = ++revision;
  const render = {forecast:corridorTab, knowledge:corridorTab, optimization:optimizationTab, compare:compareTab, ledgers:ledgersTab};
  if (!Object.hasOwn(render,tab)) return;
  s.tab = tab;
  showView("science");
  $("bench").setAttribute("aria-labelledby","tab-"+tab);
  all("[data-tab]").forEach(b=>{
    const active = b.dataset.tab === tab;
    b.setAttribute("aria-selected",String(active));
    b.tabIndex = active ? 0 : -1;
  });
  $("tab-"+tab).scrollIntoView({block:"nearest",inline:"nearest"});
  const scroll = reset ? 0 : $("bench").scrollTop;
  if (!s.meta.unit_count) {
    $("bench").replaceChildren(...(tab==="knowledge" ? clauses(s) : []),
      el("div","empty",icon("database"),el("h3","","当前项目没有工程观测"),
        note("可先讨论养护原理、查阅规范，或导入本地检测表。","fine"),button("导入地区数据",showImport,"link","upload")));
    return;
  }
  const focusStrip = document.activeElement === $("strip");
  if (reset) $("bench").replaceChildren(loading("正在读取项目资料…"));
  try {
    await render[tab](s,version);
    if (version === revision) {
      $("bench").scrollTop = scroll;
      if (focusStrip) $("strip")?.focus({preventScroll:true});
    }
  } catch (e) {
    if (version === revision) $("bench").replaceChildren(note(e.message,"error"));
  }
}
function showImport() {
  sidebar(false);
  $("upload").reset();
  $("upload").hidden = false;
  $("mapping").hidden = true;
  $("import-title").textContent = "导入地区数据";
  $("import-error").textContent = "";
  if (!$("onboard").open) $("onboard").showModal();
}
async function importAction(form, progress, fn) {
  const submit = form.querySelector(".primary"), previous = [...submit.childNodes];
  form.inert = true;
  submit.textContent = progress;
  $("import-error").textContent = "";
  try { await fn(); }
  catch (err) {
    $("import-error").textContent = err.message;
    $("import-error").scrollIntoView({block:"nearest"});
  } finally {
    form.inert = false;
    submit.replaceChildren(...previous);
  }
}
function importStep(form, fn) {
  form.onsubmit = e => {
    e.preventDefault();
    importAction(form, form.id === "upload" ? "正在读取表头和样例…" : "正在创建项目…", fn);
  };
}
const searchKey = text => text.normalize("NFKC").toLowerCase().replace(/[\s_（）()]/g,"");
function fieldMatches(opt, text) {
  return [opt.label,opt.key,...opt.aliases].some(word=>searchKey(word).includes(searchKey(text)));
}
function pickField(col, current, catalog, choose) {
  const picker = $("field-picker"), search = $("field-search"), list = $("field-results");
  $("picker-title").textContent = `为「${col}」选择标准字段`;
  const done = key => { picker.close(); choose(key); };
  $("skip-field").onclick = () => done("");
  search.value = "";
  search.oninput = () => {
    list.replaceChildren();
    let group;
    for (const opt of catalog) {
      if (!fieldMatches(opt,search.value)) continue;
      if (opt.group !== group) {
        group = opt.group;
        list.append(el("h4","",group));
      }
      const item = button(opt.label,()=>done(opt.key));
      item.setAttribute("aria-pressed",String(current === opt.key));
      if (current === opt.key) item.append(icon("check"));
      list.append(item);
    }
    if (!list.childElementCount) list.append(note("没有匹配的字段。请尝试其他名称或缩写。","fine"));
    list.scrollTop = 0;
  };
  search.onkeydown = e => {
    if (e.isComposing) return;
    const first = list.querySelector("button");
    if (e.key === "ArrowDown") { e.preventDefault(); first?.focus(); }
    if (e.key === "Enter" && search.value.trim() && list.querySelectorAll("button").length === 1) {
      e.preventDefault();
      first.click();
    }
  };
  search.oninput();
  picker.showModal();
}
function mappingCheck(rows, year) {
  const targets = new Map(), errors = [], duplicates = new Set();
  const fields = new Set(), dated = new Set();
  for (const row of rows) {
    if (!row.key) continue;
    fields.add(row.key);
    if (row.year) dated.add(row.key);
    const target = row.key + (row.year ? "@" + row.year : "");
    if (targets.has(target)) {
      const other = targets.get(target);
      duplicates.add(other.col);
      duplicates.add(row.col);
      errors.push(`「${other.col}」和「${row.col}」都匹配了${row.label}，请只保留一列。`);
    }
    targets.set(target,row);
  }
  const fromLocation = !fields.has("segment_id") && ["route_id","direction_code","start_m","end_m"].every(k=>fields.has(k));
  const needsYear = !fields.has("as_of_year") && !dated.size;
  if (!fields.has("route_id")) errors.push("请匹配路线编码。");
  if (!fields.has("pci_standard_t")) errors.push("请匹配标准 PCI。");
  if (!fields.has("segment_id") && !fromLocation) errors.push("请匹配单元编号，或补齐行车方向、起点桩号和终点桩号。");
  if (needsYear && !year) errors.push("请填写检测年份或匹配年份列。");
  if (dated.size && fields.has("as_of_year")) errors.push("请在检测年份列和分年指标之间选择一种。");
  for (const key of dated) if (targets.has(key)) errors.push(`${targets.get(key).label} 同时有分年和未分年的列，请核对年份。`);
  return {fields,fromLocation,needsYear,errors,duplicates};
}
function renderMapping(data, p, projectName, savedOverrides = "") {
  const form = $("mapping"), info = p.profile, catalog = data.field_options;
  const byKey = new Map(catalog.map(opt=>[opt.key,opt]));
  const multi = info.sheet_names.length > 1;
  const defaultName = (p.file_path.replace(/\.[^.]+$/,"") + (multi ? "_" + info.sheet_name : ""))
    .replace(/[^\p{L}\p{N}_-]/gu,"_").slice(0,96);
  const id = Object.assign(el("input"),{name:"project",required:true,maxLength:96,value:projectName ?? defaultName});
  const overrides = Object.assign(el("textarea"),{rows:4,placeholder:"{}",value:savedOverrides});
  const sheet = select("import-sheet","工作表",info.sheet_names.map(n=>[n,n]),info.sheet_name, name=>{
    const control = $("import-sheet");
    importAction(form,"正在读取工作表…",async()=>{
      control.value = info.sheet_name;
      const next = await api(query("/projects/preview_sheet"),{staging_token:data.staging_token,sheet_name:name});
      renderMapping(data,next,id.value === defaultName ? null : id.value,overrides.value);
    });
  });
  sheet.hidden = !info.sheet_name;
  const year = input("import-year",info.suggested_year ? "检测年份（取自表名）" : "整表检测年份",info.suggested_year,
    {id:"import-year",min:1900,max:2099,step:1,placeholder:"填写四位年份"});
  const grade = select("grade","默认公路等级",[["","不设置"],["expressway","高速公路"],["class_1","一级公路"],
    ["class_2","二级公路"],["class_3","三级公路"],["class_4","四级公路"]]);
  const search = Object.assign(el("input"),{type:"search",placeholder:"查找原始列或中文字段",autocomplete:"off"});
  search.setAttribute("aria-label","筛选匹配表");
  const filter = el("select");
  filter.setAttribute("aria-label","按匹配状态筛选");
  const summary = el("strong"), feedback = el("div","map-feedback"), empty = note("未找到对应的列。","fine");
  feedback.setAttribute("role","status");
  const create = el("button","primary","确认匹配并创建项目");
  const rows = info.columns.map(col=>{
    const [key,year] = (Object.hasOwn(p.mapping,col) ? p.mapping[col] : "").split("@");
    const unit = el("select");
    unit.setAttribute("aria-label",col + " 单位");
    const row = {col,key,year,unit};
    row.pick = button("",()=>pickField(col,row.key,catalog,key=>{
      row.key = key;
      if (!byKey.get(key)?.dated) row.year = "";
      updateField(row);
      refresh();
    }),"field-choice");
    row.pick.setAttribute("aria-haspopup","dialog");
    row.date = Object.assign(el("input"),{type:"number",min:1900,max:2099,step:1,placeholder:"随表",value:year || ""});
    row.date.setAttribute("aria-label",col + " 指标年份");
    row.date.oninput = () => { row.year = row.date.value; refresh(); };
    const example = el("span","map-example",info.samples[col] ?? "—");
    example.title = example.textContent;
    row.cells = [el("b","",col),example,number(info.missingness[col]),row.pick,el("div","",unit,row.date)];
    updateField(row);
    return row;
  });
  function updateField(row) {
    const {col,key,pick,unit,date} = row;
    const opt = byKey.get(key);
    row.label = opt?.label || "跳过此列";
    row.reference = Boolean(opt?.reference);
    pick.textContent = row.label;
    pick.classList.toggle("skip",!key);
    pick.classList.toggle("reference",row.reference);
    pick.setAttribute("aria-label",col + " 对应字段，" + row.label + (row.reference ? "，仅查阅" : ""));
    unit.hidden = !["start_m","end_m","segment_length_m"].includes(key);
    if (!unit.hidden) {
      const units = [["m","米"],["km","千米"]];
      if (key !== "segment_length_m") units.push(["K+m","K+米"]);
      options(unit,units,unit.value || p.unit_hints[col]);
    }
    date.hidden = !byKey.get(key)?.dated;
    date.value = row.year || "";
  }
  const grid = table(["原始列","样例值","缺失数","中文标准字段","单位 / 年份"],rows.map(r=>r.cells));
  grid.querySelectorAll("tbody tr").forEach((tr,i)=>rows[i].tr=tr);
  function filterRows() {
    let visible = 0;
    for (const row of rows) {
      const visibleStatus = !filter.value || filter.value === (row.reference ? "reference" : row.key ? "matched" : "skipped");
      const hit = searchKey(row.col).includes(searchKey(search.value)) || row.key && fieldMatches(byKey.get(row.key),search.value);
      row.tr.hidden = !(visibleStatus && hit);
      if (!row.tr.hidden) visible++;
    }
    empty.hidden = visible !== 0;
  }
  function refresh() {
    const checked = mappingCheck(rows,$("import-year").value);
    const count = rows.filter(r=>r.key && !r.reference).length;
    const reference = rows.filter(r=>r.reference).length;
    const skipped = rows.length - count - reference;
    summary.textContent = `已匹配 ${count} 列，${reference ? "仅查阅 " + reference + " 列，" : ""}跳过 ${skipped} 列`;
    options(filter,[["","全部列"],["matched","已匹配"],["reference","仅查阅"],["skipped","已跳过"]],filter.value);
    grade.hidden = checked.fields.has("highway_grade");
    year.hidden = !checked.needsYear;
    $("import-year").disabled = year.hidden;
    for (const row of rows) row.tr.classList.toggle("conflict",checked.duplicates.has(row.col));
    const notes = [];
    if (checked.fromLocation) notes.push(checked.fields.has("lane_code") ?
      "单元编号按路线、方向、车道和起终点生成。" : "按路线、方向和起终点生成单元编号，车道留空。");
    const scales = new Set(rows.filter(r=>!r.unit.hidden).map(r=>r.unit.selectedOptions[0].text));
    if (checked.fields.has("pci_standard_t")) notes.push("请确认 PCI 为标准值。");
    if (scales.size) notes.push(`里程按${[...scales].join("、")}读取。`);
    if (rows.some(r=>r.year) && rows.some(r=>!r.date.hidden && !r.year)) notes.push("未标年份的指标只计入最新一年。");
    if (info.duplicate_rows) notes.push(`原表有 ${number(info.duplicate_rows)} 行重复记录。`);
    if (info.conflicting_rows) notes.push(`初次匹配发现 ${number(info.conflicting_rows)} 行主键冲突。`);
    feedback.textContent = (checked.errors.length ? checked.errors : notes).join("");
    feedback.classList.toggle("warn",checked.errors.length > 0);
    create.disabled = checked.errors.length > 0;
    filterRows();
  }
  search.oninput = filter.onchange = () => { filterRows(); grid.scrollTop = 0; };
  for (const row of rows) row.unit.onchange = refresh;
  search.onkeydown = e => { if (e.key === "Enter") e.preventDefault(); };
  year.querySelector("input").oninput = refresh;
  form.replaceChildren(el("div","map-file",el("h3","",p.file_path),`${number(info.row_count)} 行，${info.columns.length} 列`),
    el("div","map-settings",sheet,el("label","","新项目编号",id),year,grade),feedback,
    el("div","map-tools",summary,search,filter),grid,empty,
    disclosure("本地单价、寿命与其他项目参数",el("label","","项目参数 JSON",overrides)),
    el("div","options",button("重新选表",showImport),create));
  $("upload").hidden = true;
  $("import-title").textContent = "匹配地区数据字段";
  form.hidden = false;
  $("onboard").scrollTop = 0;
  refresh();
  importStep(form,async()=>{
    let meta;
    try { meta = JSON.parse(overrides.value || "{}"); }
    catch { throw new Error("项目参数格式有误，请检查 JSON 的引号、逗号和括号。"); }
    if (!meta || typeof meta !== "object" || Array.isArray(meta)) throw new Error("项目参数须为 JSON 对象。");
    if (info.sheet_name) meta.sheet_name = info.sheet_name;
    if (!year.hidden) meta.as_of_year = $("import-year").valueAsNumber;
    if (!grade.hidden && $("grade").value) meta.highway_grade = $("grade").value;
    const columns = Object.create(null);
    meta.unit_hints = Object.create(null);
    for (const row of rows) {
      if (row.key) columns[row.col] = row.key + (row.year ? "@" + row.year : "");
      if (!row.unit.hidden) meta.unit_hints[row.col] = row.unit.value;
    }
    if (!/^[\p{L}\p{N}_-][\p{L}\p{N}_.-]*$/u.test(id.value.trim())) throw new Error("项目编号可用中文、字母、数字、下划线和短横线，不能以点开头。");
    const result = await api(query(`/projects/${enc(id.value.trim())}/confirm_mapping`),
      {staging_token:data.staging_token,mapping:columns,metadata_overrides:meta});
    $("onboard").close();
    projects = (await api(query("/projects"))).projects;
    await chooseProject(result.project_id);
    toast(`已导入 ${result.project_id}，共 ${number(result.unit_count)} 个单元。`);
  });
}
importStep($("upload"),async()=>{
  const file = $("file").files[0];
  if (!file) return;
  const payload = new FormData();
  payload.append("file",file);
  const data = await api(query("/projects/upload"),payload);
  if (!data.field_options) throw new Error("服务仍在使用旧版字段表，请重启 V5.2 工作台后重试。");
  renderMapping(data,data.proposal);
});
$("profile").onchange = updateMode;
$("project").onchange = e => chooseProject(e.target.value);
$("sessions").onchange = e => chooseProject(state.meta.project_id,false,e.target.value);
$("new-session").onclick = () => chooseProject(state.meta.project_id,true);
$("import-button").onclick = showImport;
$("menu-button").onclick = () => sidebar(!$("sidebar").classList.contains("open"));
$("scrim").onclick = () => sidebar(false);
document.addEventListener("keydown",e=>{ if (e.key === "Escape") sidebar(false); });
all("[data-close]").forEach(b=>b.onclick=()=>b.closest("dialog").close());
all("[data-view]").forEach(b=>b.onclick=()=>b.dataset.view==="science" ? openTab(state.tab) : showView("dialogue"));
all("[data-tab]").forEach(b=>b.onclick=()=>openTab(b.dataset.tab));
$("tabs").onkeydown = e => {
  const tabs = all("[data-tab]"), i = tabs.indexOf(document.activeElement);
  if (i<0 || !["ArrowRight","ArrowLeft","Home","End"].includes(e.key)) return;
  e.preventDefault();
  const next = e.key==="Home" ? 0 : e.key==="End" ? tabs.length-1 : (i+(e.key==="ArrowRight"?1:-1)+tabs.length)%tabs.length;
  tabs[next].focus();
  tabs[next].click();
};
$("message").oninput = e => {
  e.target.style.height = "auto";
  e.target.style.height = Math.min(140,e.target.scrollHeight) + "px";
  $("send").disabled = busy || !state.sid || !e.target.value.trim();
};
$("message").onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
};
$("composer").onsubmit = e => { e.preventDefault(); send($("message").value.trim()); };
try {
  const [data] = await Promise.all([api(query("/projects")),health()]);
  projects = data.projects;
  await chooseProject(projects.find(p=>p.project_id===ROAD)?.project_id || projects[0].project_id);
} catch (err) { $("feed").replaceChildren(note(err.message,"error")); }
