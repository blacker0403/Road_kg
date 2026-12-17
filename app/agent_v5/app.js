// All text, including imported column names, model prose and evidence, stays in text nodes.
import {planningUI} from "./planning_ui.js";
import {thinkingPanelUI, planningTools, syncMission} from "./thinking_panel_ui.js";
import {decisionReviewUI, reviewTool} from "./decision_review_ui.js";
import {countermeasuresUI, decayModels} from "./countermeasures_ui.js";
import {projectName, projectUI} from "./project_ui.js";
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
const tiers = {empty:"通用知识", no_fwd:"部分字段缺失", no_history:"历史不足", pci_only:"仅 PCI", full:"基础指标齐备"};
const profiles = {pro:"Pro", standard:"Standard", offline:"Offline"};
const growthScenarios = {baseline:"基准", low:"低增长", medium:"中增长", high:"高增长"};
const sources = {model_raw:"模型原稿", model_augmented:"模型回答与本地资料", model_repaired:"修订稿", model_partial:"局部保留", local_direct:"本地直答", local_fallback:"本地回退（历史）", execution_failed:"执行未完成",partial_results:"部分完成"};
const topics = {identity:"模型身份", profiles:"运行模式", overview:"养护能力", tools:"工具清单", usage:"使用方法",
  parameters:"参数与默认值", clock:"当前时间"};
const outcomes = {preserved:"保留原答", supplemented:"保留并补充", repaired:"模型修订后通过", partial:"保留已核对的部分",
  overridden:"由本地答复替换", rejected:"未通过核验"};
const directReasons = {runtime_facts:"补充当前配置或工具信息", clarification_required:"需澄清指代",
  plan_guard:"按已保存的方案核对", verification_failed:"存在未核实的说法", delivery_guard:"尚未确认导出",
  delivery_result:"按实际导出结果答复"};
const tools = {...planningTools,query_engineering_facts:"工程事实", search_domain_knowledge:"规范检索", run_deontic_screening:"工法筛查",
  optimize_combinatorial_voi:"补测组合", predict_pavement_performance:"实时预测", query_archived_forecast:"归档预测",
  compute_smaa_ranking:"SMAA-2 排序", analyze_treatment_lcca:"寿命周期费用", solve_sectional_portfolio:"连片优化",
  compare_portfolio_plans:"方案对比", inspect_engineering_ledger:"台账查阅",preview_maintenance_library:"多目标项目库试排",
  review_forecast_models:"模型回看",adapt_maintenance_program:"缺口诊断与方案重排",investigate_treatment_gap:"单元及规范复核"};
const modes = {live_inference:"实时推理", archived_query:"归档查询", live_optimization:"实时优化", counterfactual:"反事实情景"};
const reasons = {unknown_receipt:"引用了不存在的回执", numeric_mismatch:"数值与依据不符", invalid_claim_binding:"声明无法定位",
  execution_mode_mismatch:"执行方式不符", mixed_plan_versions:"混用了方案版本", ood_warning_missing:"缺少外推提示",
  unsupported_citation:"引用依据不足", unsupported_capability:"模型或工具标识与当前可用范围不符", unbound_quantity:"原答中有数字缺少依据",
  invalid_receipt:"回执无效", inactive_plan:"引用了非活动方案"};
let state = {}, projects = [], capabilities, llm, busy = false, revision = 0, timer, regionalEnabled = false;
let planningEnabled = false;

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
  b.addEventListener("click", () => Promise.resolve().then(fn).catch(error => toast(error.message)));
  return b;
}
const note = (message, cls = "notice") => el("p", cls, message);
const loading = message => el("div", "loading", message);
const tag = (message, cls = "") => el("span", "tag " + cls, message);
const disclosure = (title, ...content) => el("details", "", el("summary", "", title), ...content);
const details = (title, data) => disclosure(title, el("pre", "", JSON.stringify(data, null, 2)));
const panel = (symbol, title, ...children) => el("section", "panel", el("div", "head", el("h3", "", icon(symbol), title)), ...children);
const metrics = entries => el("div", "metrics", entries.map(([key, value]) => el("div", "", key, el("strong", "", fmt(value)))));
const badges = r => el("div", "tagline", tag(r.result?.indicators ? "原表统计" : label(modes, r.execution_mode), "mode"),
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
    const message=Array.isArray(reason) ? reason.map(e => e.loc.at(-1) + " · " + e.msg).join("，") : reason;
    throw Object.assign(new Error(response.status>=500 ? "工作台服务暂时无法完成请求。" : message || `请求失败（${response.status}）`),{status:response.status});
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
  regionalEnabled = response.regional_workbench === true;
  planningEnabled = response.planning_workbench === true;
  $("thinking-toggle").hidden = !response.agentic_v5_3;
  const chosen = $("profile").value || llm.default_profile;
  options($("profile"), Object.entries(capabilities.profiles).map(([key, spec]) =>
    [key, spec.model ? `${profiles[key]} (${spec.model})` : profiles[key]]), chosen);
  updateMode();
}
function setBusy(locked) {
  busy = locked;
  for (const card of all(".mission-card")) card.inert=busy;
  for (const id of ["profile", "sessions", "project", "new-session", "import-button", "manage-projects", "region-button","parameter-button","library-button"]) $(id).disabled = busy;
  updateComposer(!busy && document.activeElement === $("message"));
  all("[data-task], [data-view=science], #solve button[type=submit]").forEach(b => b.disabled = busy || !state.sid);
}
function sidebar(open) {
  $("sidebar").classList.toggle("open", open);
  $("menu-button").setAttribute("aria-expanded", String(open));
  $("scrim").hidden = !open;
}
function showView(name) {
  closeTasks();
  $("dialogue").hidden = name !== "dialogue";
  $("science").hidden = name !== "science";
  all("[data-view]").forEach(b => b.setAttribute("aria-pressed", String(name === b.dataset.view)));
}
function hasTransitions(meta) {
  const history = meta.history_coverage;
  return Boolean(history?.consecutive_pairs || history?.interpolation?.fields?.pci_standard_t);
}
function tasks(meta) {
  const general = [["book","查阅养护规范","查规范，微表处对路面抗滑和车辙有哪些适用条件？"],
    ["route","讨论车辙成因","如何区分车辙的成因和基层变形？"], ["upload","准备项目资料","导入检测数据需要哪些字段？"]];
  if (!meta.unit_count) return general;
  const road = meta.project_id === ROAD;
  const year = meta.years.at(-1);
  const rows = road ? [["route","养护需求初筛","请分析广云高速的养护需求并做工法初筛。"],
    ["chart","五年衰减预测","未来五年衰减最快的路段有哪些？"], general[0]] : [
    ["route","评价项目路况",`评价一下全项目 ${year} 年的路况怎么样。`],
    hasTransitions(meta) ? ["chart","五年衰退预测",`以 ${year} 年为起报年，预测全项目未来五年 PCI 衰退趋势。`] :
      ["chart","次年路况预测","请预测次年路面性能，并说明外推风险。"],
    ["book","结合地区资料分析",`结合地区资料，分析全项目 ${year} 年的养护需求。`], general[0]];
  if (planningEnabled && !road) {
    rows.splice(1,0,["filter","检查建库条件",`检查全项目 ${year} 年的建库条件，检测数据是否齐全？`]);
    rows.splice(1,0,["spark","自主决策","按项目目标自主决策，查找缺口并调整方案"]);
    rows.push(["stack","五年项目库预览","预览全项目未来五年养护规划项目库"]);
  }
  if (meta.completeness_tier !== "pci_only") {
    if (meta.input_coverage?.ranking !== 0) rows.push(["stack","候选单元排序","只做本项目的 SMAA 排序，给出前 5 名。"]);
    if (road) rows.push(["filter","500 万元连片试排","请按 500 万元预算试排连片投资组合。"]);
    if (meta.input_coverage?.pricing !== 0) rows.push(["book","年度报告与台账","生成年度养护建议报告和六张台账。"]);
  }
  return rows;
}
function commandTasks(value, meta) {
  const input = value.trimStart();
  if (!input.startsWith("/") && !input.startsWith("／")) return null;
  const term = input.slice(1).trim().toLowerCase();
  const rows = tasks(meta);
  const named = rows.filter(([, title]) => title.toLowerCase().includes(term));
  return named.length ? named : rows.filter(([, , text]) => text.toLowerCase().includes(term));
}
function runTask(title, text) {
  return title === "自主决策" ? review.setup() : send(text);
}
function closeTasks() {
  $("task-menu").hidden = true;
  $("task-toggle").setAttribute("aria-expanded", "false");
  $("message").removeAttribute("aria-activedescendant");
}
function dismissTasks() {
  if (["/", "／"].includes($("message").value.trim())) $("message").value = "";
  updateComposer(false);
}
function selectTask(index) {
  const items = $("task-list").children;
  if (!items.length) return;
  const selected = items[(index + items.length) % items.length];
  for (const item of items) item.setAttribute("aria-selected", String(item === selected));
  $("message").setAttribute("aria-activedescendant", selected.id);
  selected.scrollIntoView({block:"nearest"});
}
function updateComposer(open = true) {
  const field = $("message"), ready = !busy && state.sid;
  const rows = ready ? commandTasks(field.value, state.meta) : null;
  $("task-toggle").disabled = !ready || (!!field.value.trim() && !rows);
  $("send").disabled = !ready || !field.value.trim() || rows?.length === 0;
  closeTasks();
  if (!open || !rows) return;
  $("task-list").replaceChildren(...rows.map(([symbol, title, text], index) => {
    const item = button("/" + title, () => {
      field.value = "";
      updateComposer();
      return runTask(title, text);
    }, "", symbol);
    item.id = "task-" + index;
    item.tabIndex = -1;
    item.setAttribute("role", "option");
    item.append(el("small", "", text));
    return item;
  }));
  $("task-empty").hidden = rows.length > 0;
  $("task-menu").hidden = false;
  $("task-toggle").setAttribute("aria-expanded", "true");
  selectTask(0);
}
function renderProject() {
  const m = state.meta;
  const regional = regionalEnabled && m.data_source === "project_parquet";
  $("region-button").hidden = $("tab-region").hidden = !regional;
  $("parameter-button").hidden = $("library-button").hidden = $("tab-library").hidden = !(regional && planningEnabled);
  $("project-badge").textContent = $("project-badge").title = projectName(m);
  $("tier").textContent = regional && m.input_coverage?.pricing < m.unit_count ? "建库有待补项" : label(tiers, m.completeness_tier);
  options($("project"), projects.map(p => [p.project_id, projectName(p)]), m.project_id);
  $("project").title = projectName(m);
  const stats = m.unit_count ? [[regional ? "当年路线" : "路线", currentRoutes(m).length + " 条"], [regional ? "当年单元" : "登记单元", number(m.unit_count) + " 个"],
    ["检测年份", [...new Set([m.years[0], m.years.at(-1)])].join(" – ")]] : [["资料范围", "规范与工法"]];
  if (m.years.length > 1 && m.history_coverage?.observations) stats.push(["历年检测",number(m.history_coverage.observations)+" 条"],
    ["相邻年实测 PCI",number(m.history_coverage.consecutive_pairs)+" 对"]);
  if (m.history_coverage?.interpolation?.cells) stats.push(["线性插值",number(m.history_coverage.interpolation.cells)+" 项"]);
  $("project-stats").replaceChildren(el("div", "caption", icon("database"), "项目概况"),
    ...stats.map(([k,v]) => el("div", "row", k, el("b", "", v))));
  if (m.import_issues?.missing_markers) $("project-stats").append(note(
    `${number(m.import_issues.missing_markers)} 个指标标为缺测，已保留原始标记。`,"fine"));
  if (m.import_issues?.count || m.import_issues?.excluded_observations) $("project-stats").append(note(
    `导入时发现 ${m.import_issues.count} 项异常，排除 ${m.import_issues.excluded_observations} 条观测。详见项目内 import_issues.jsonl。`,"diagnostic"));
}
function constraints() {
  const c = state.constraints;
  const last=state.turns.at(-1);
  if (last?.route_kind==="agentic_v5_3" && last.review_goal) {
    const origin=state.hitl && state.turns.find(t=>t.hitl_checkpoint?.checkpoint_id===state.hitl.checkpoint_id);
    const g=origin?.review_goal || last.review_goal, p=state.meta.parameters;
    const funds=g.investment_yuan ?? (g.library_years===1?p.budget_yuan:p.planning.total_yuan);
    const labels=[g.route_id || "全项目",g.library_years===1?"年度":"五年",g.metric,
      funds==null?(g.library_years===5 && p.planning.annual_yuan.some(v=>v!=null)?"按逐年上限":"预算待确认"):"预算 "+wan(funds),
      state.hitl?.parameter_version && state.hitl.parameter_version!==state.meta.parameter_version?"参数已更新":state.hitl?.hitl_id];
    $("constraints").replaceChildren(...labels.filter(Boolean).map(text=>el("span","",text)));
    return;
  }
  const prior=last?.review_source_turn ? state.turns.find(t=>t.turn_idx===last.review_source_turn) : last;
  const advice=prior?.verification.ok && prior?.review_goal && prior.receipts.find(r=>r.tool_name===reviewTool)?.result;
  if (advice) {
    const funds=advice.decision_review.budget_yuan;
    $("constraints").replaceChildren(...[
      "上次决策 · "+(advice.route_id || "全项目")+" · "+(advice.horizon===1?"年度":"五年"),
      advice.parameter_version!==state.meta.parameter_version?"参数已更新":funds==null?"未设资金上限":"有效上限 "+wan(funds)
    ].map(text=>el("span","",text)));
    return;
  }
  const analysis = last && regionalResult(last);
  const scope = analysis?.scope;
  const roads = scope ? (scope.route_ids || (scope.route_id ? [scope.route_id] : [])) : c.route_ids;
  const count = scope ? scope.segment_ids?.length || (scope.segment_id ? 1 : 0) : c.segment_ids.length;
  const entries = !state.meta.unit_count ? ["通用知识"] : [
    roads.length ? roads.map(routeName).join("、") : scope?.region ? null : state.meta.project_id === ROAD ? "全网" : "全项目",
    count ? `${count} 个单元` : null,
    analysis && [analysis.as_of_year+" 年",scope.region,scope.direction_code].filter(Boolean).join(" · ") || null,
    c.budget_yuan ? "预算 " + wan(c.budget_yuan) : null,
    c.excluded_treatments.length ? "禁用 " + c.excluded_treatments.map(methodName).join("、") : null,
    c.allowed_treatments ? "允许 " + c.allowed_treatments.map(methodName).join("、") : null, state.latest];
  $("constraints").replaceChildren(...entries.filter(Boolean).map(text => el("span", "", text)));
}
function welcome() {
  const m = state.meta;
  const starters = tasks(m).slice(0,3).map(([symbol, title, text]) => {
    const b = button(text, () => runTask(title, text), "", symbol);
    b.dataset.task = title;
    b.append(icon("arrow"));
    return b;
  });
  return el("div", "welcome", $("landscape").content.cloneNode(true),
    el("h2", "", m.unit_count ? "从哪段路开始分析？" : "今天想讨论哪类养护问题？"),
    note(m.unit_count ? `${m.years.at(-1)} 年覆盖 ${currentRoutes(m).length} 条路线、${number(m.unit_count)} 个单元。` +
      (hasTransitions(m) ? `已合并 ${m.years.length} 年检测数据，可查看五年规划情景。` : "可先查路况，再比较养护方案。") :
      "可以直接讨论工法、查阅规范，也可以导入本地检测表。", "intro"),
    el("div", "starters", starters));
}
const routeName = id => label(state.catalog.route_names, id);
const methodName = id => label(state.catalog.treatments, id);
const currentRoutes = meta => meta.history_coverage?.current_routes || meta.route_ids;
const management = projectUI({$,el,button,note,number,api,query,drawer,projects:()=>projects,current:()=>state.meta.project_id,
  async sync(active) {
    projects=active;
    const selected=projects.find(p=>p.project_id===state.meta.project_id);
    if (!selected) return chooseProject(projects.find(p=>p.project_id===ROAD)?.project_id || "empty");
    state.meta.display_name=selected.display_name;
    state.meta.management_version=selected.management_version;
    renderProject();
  }});
const methods = countermeasuresUI({$,el,tag,note,panel,disclosure,details,button,table,select,number,wan,extent,
  view,drawer,openTab,grid,chart,scale:(...args)=>scale(...args),svgNode,txt:(...args)=>txt(...args),loading,legend,
  revision:()=>revision,state:()=>state,importedValue,comparePriorYear,edit:(s,i)=>planning.edit(s,null,null,i)});
const review=decisionReviewUI({$,el,button,select,input,note,table,disclosure,number,drawer,extent,api,sessionURL,
  openTab,state:()=>state,currentRoutes,routeName,methods,send,projectName,inspect,
  edit:(i,id)=>planning.edit(state,null,null,i,id)});
const planning = planningUI({$,el,tag,button,select,input,table,note,panel,disclosure,details,metrics,number,api,query,projectName,methods,
  projectURL,drawer,wan,extent,importedValue,currentRoutes,toast,openTab,routeName,loading,review,
  state:()=>state,projects:()=>projects,revision:()=>revision,update:updateProjectParameters});
function updateProjectParameters(s,meta,refresh=true) {
    if (state!==s) return;
    s.meta = meta;
    projects = projects.map(m=>m.project_id===meta.project_id ? meta : m);
    s.libraryPage=s.libraryChoice=s.edits=s.solveResult=s.voi=null;
    s.book=s.decayModel=s.methodA=s.methodB=s.trialSegment=null;
    s.voiBudget=meta.parameters.voi_budget_yuan==null ? null : meta.parameters.voi_budget_yuan/10000;
    s.useParameterBudget=true;
    if (!s.latest) s.constraints.budget_yuan=meta.parameters.budget_yuan;
    renderProject();constraints();
    if (refresh && s.turns.some(t=>t.review_goal)) renderFeed();
}
const routes = (history = false) => (history ? state.meta.route_ids : currentRoutes(state.meta)).map(id => [id, routeName(id)]);
const plans = () => [...(state.catalog.archived_available ? [["archived", "归档方案"]] : []),
  ...state.catalog.plans.map(p => [p.plan_id, `${p.plan_id} · ${wan(p.budget_yuan)}`])];
async function chooseProject(id, fresh = false, sid = null) {
  sidebar(false);
  showView("dialogue");
  const s = state = {meta:projects.find(p => p.project_id === id), tab:"forecast", turns:[], constraints:{}};
  thinking.display();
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
    syncMission(s,history);
    s.constraints = history.constraints;
    if (s.meta.parameters?.voi_budget_yuan!=null) s.voiBudget=s.meta.parameters.voi_budget_yuan/10000;
    s.latest = history.latest_plan_id;
    s.plan = s.latest || (catalog.archived_available ? "archived" : catalog.latest_plan_id);
    s.route = s.constraints.route_ids[0] || currentRoutes(s.meta)[0];
    s.segment = s.constraints.segment_ids[0];
    if (!$("tab-region").hidden) s.tab = "region";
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
  $("drawer-body").replaceChildren(...body.filter(item=>item!=null && item!==false));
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
  const stats = t.receipts.find(r=>r.result.indicators);
  const textBlocks = stats ? t.answer.replaceAll("["+stats.receipt_id+"] archived_query","["+stats.receipt_id+"] · 原表统计")
    .split(/(?<=。)(?=按原表|分方向看|路面综合状况|结合|可在地区资料|未找到适用)|\n\n+/) : t.answer.split(/\n\n+/);
  // Only local emphasis and references resolving to this very turn are interactive.
  for (const text of textBlocks) {
    const p = el("p");
    const localized = text.replace(/(\[E\d+\]) (archived_query|live_inference|live_optimization|counterfactual)\b/g,
      (_,ref,mode)=>ref+" · "+label(modes,mode));
    for (const part of localized.split(/(\[E\d+\]|\*\*[^*\n]+\*\*)/g)) {
      if (/^\[E\d+\]$/.test(part)) p.append(reference(t, part.slice(1,-1)));
      else if (part.startsWith("**") && part.endsWith("**")) p.append(el("strong", "", part.slice(2,-2)));
      else p.append(document.createTextNode(part));
    }
    body.append(p);
  }
  return body;
}
function renderTurn(t) {
  const agentic=t.route_kind==="agentic_v5_3";
  const issues=t.execution_issues || [];
  const failed=issues.length>0;
  const verified = t.receipts.length > 0 && t.verification.ok;
  const status = !t.receipts.length ? "无工程回执" : verified ? "工程回执已核验" : "工程回执未通过";
  const local = failed || t.final_source === "local_fallback" || t.final_source === "model_partial";
  const decision=verified && t.review_goal && t.receipts.find(r=>r.tool_name===reviewTool);
  const originLabel=t.review_source_turn?"建议追问":decision || agentic?"自主决策":label(sources,t.final_source);
  const source = tag(originLabel, local ? "warn" : "source");
  const origin = el("div", "byline", el("span","avatar",icon("road")), "养护助手", source,
    el("small", "", `${profiles[t.profile]} · ${number(t.latency_ms/1000,2)} 秒`));
  const checks = el("div", "checks", tag(status, failed ? "warn" : verified ? "verified" : t.receipts.length ? "warn" : "neutral"),
    verified && !t.llm_usage.length && el("span","","本地计算 · 未请求外部模型"),
    t.thinking_trace?.length>0 && button("查看本轮 "+t.thinking_trace.length+" 步",()=>thinking.inspect(t),"link","split"));
  const trace = el("div", "trace", note(`${t.route_kind} · ${t.stop_reason} · 模型请求 ${t.llm_usage.length} 次 · 工具执行 ${t.tool_calls.length} 次`, "fine"));
  const stages={planning:"任务规划",binding:"参数与范围",execution:"工具执行",synthesis:"综合回答",verification:"证据核验",delivery:"交付"};
  if (failed) trace.prepend(...issues.map(i=>el("section","execution-issue",
    el("strong","",[label(stages,i.stage),i.tool && label(tools,i.tool)].filter(Boolean).join(" · ")),
    el("p","",i.message),el("p","",i.next_step),el("small","",i.code))));
  for (const r of t.receipts) {
    const ready=r.result.readiness;
    if (ready) {
      const missing=Object.values(ready.missing);
      if (missing.length) trace.append(table(["建库待补字段","缺项数","原表位置示例"],missing.map(v=>[
        v.label,number(v.count),el("div","source-rows",v.examples.map(x=>el("p","",x)))])));
      trace.append(disclosure("可选指标缺测统计",table(["指标","缺测单元数"],
        Object.entries(ready.optional_missing).map(([k,v])=>[k,number(v)]))));
    }
    if (r.result.quality_rates) trace.append(planning.rates(r.result.quality_rates) || note("无可核算优良路率的有效里程。","fine"));
  }
  trace.append(note(`来源 ${t.final_source} · 草稿 ${t.draft_status} · 证据 ${t.evidence_status}`,"fine"));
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
  timeline.open = failed || !agentic && t.receipts.some(r=>r.result.readiness);
  const card=agentic && verified && thinking.render(t);
  const article = el("article", "answer", origin, card || (decision?review.render(t,decision.result):prose(t)), checks);
  if (agentic && !t.review_source_turn) article.dataset.decision=t.turn_idx;
  if (decision || card) trace.prepend(disclosure("对话原文与引用",prose(t)));
  if (!agentic && t.execution_batches?.length && t.tool_calls.length > 1)
    article.insertBefore(note("执行顺序 · " + t.execution_batches.map(batch =>
      batch.length>1 && new Set(batch).size===1 ? label(tools,batch[0])+" × "+batch.length :
        batch.map(k => label(tools,k)).join(" + ")).join(" → "), "fine"), checks);
  if (t.draft_rejections.length || t.repair_outcome !== "not_needed") {
    const codes = t.draft_rejections.map(code => `${label(reasons,code)} (${code})`);
    trace.append(note([`修复结果 ${t.repair_outcome} · 模型修复 ${t.repair_attempts} 次`, ...codes].join(" · "), "diagnostic"));
  }
  for (const text of new Set([...t.verification.errors, ...t.verification.warnings, ...t.diagnostics]))
    if (!issues.some(i=>i.message===text) && !t.answer.includes(text)) trace.append(note(text, "fine"));
  article.append(timeline);
  const regional = regionalResult(t);
  const preview=t.receipts.find(r=>r.tool_name==="preview_maintenance_library");
  if (t.review_plan && t.review_goal && t.verification.ok)
    article.append(button("核对目标并开始分析",()=>review.setup(t.review_goal),"","spark"));
  if (t.review_source_turn) {
    article.append(button("回到第 "+t.review_source_turn+" 轮建议",()=>{
      $("feed").querySelector('[data-decision="'+t.review_source_turn+'"]')?.scrollIntoView({block:"start"});
    },"link","arrow"));
  }
  if (decision || agentic) return [el("div", "user", t.message), article];
  if (preview && planningEnabled) {
    article.append(button("按当前参数查看年度计划和方案比较",()=>{
      const d=preview.result;
      state.libraryChoice={horizon:d.horizon,route_id:d.route_id,metric:d.metric,strategy:d.strategy,decay_model:d.decay_model,investment_yuan:d.investment_yuan};
      if (d.parameter_version!==state.meta.parameter_version) toast("项目参数有更新，正在按当前设置重新预览。");
      state.libraryPage=null;state.previewFromChat=true;return openTab("library");
    },"link","stack"));
  } else if (regional) {
    const title = regional.indicators ? "查看分级与地区资料" : regional.horizon_years===5 ? "查看五年预测曲线" : "查看预测曲线";
    article.append(button(title, () => {
      if (showReceiptPlot(regional)) return drawer("本轮范围的 PCI 衰退预测",projectionView(regional,state));
      syncContext(t);
      return openTab("region",true,regional.indicators ? null : "regional-forecast");
    },"link","arrow"));
  } else if (t.stop_reason === "privacy_blocked" && !$("tab-region").hidden) {
    article.append(button("评价已导入项目",()=>send(tasks(state.meta)[0][2]),"link","chart"));
  } else if (t.active_tab_hint && (t.receipts.length || t.delivery)) {
    article.append(button(t.delivery ? "预览报告与台账" : "在研究工作台查看", () => {
      if (t.latest_plan_id) state.plan = t.latest_plan_id;
      syncContext(t);
      return openTab(t.active_tab_hint);
    }, "link", "arrow"));
  }
  return [el("div", "user", t.message), article];
}
function regionalResult(t) {
  if (t.route_kind==="agentic_v5_3" || !regionalEnabled || state.meta.data_source !== "project_parquet") return;
  return t.receipts.find(r=>r.result.indicators || ["regional_markov","regional_curves"].includes(r.result.model_source))?.result;
}
// A one-route selector cannot represent a multi-route result. Present its
// computed receipt as-is, also preserving a shorter planning horizon.
function showReceiptPlot(result) {
  return result.envelope?.length && (result.scope.route_ids?.length>1 || result.scope.segment_ids?.length>1 ||
    result.horizon_years !== 5);
}
function renderFeed() {
  const feed = $("feed");
  thinking.display(state.turns.at(-1));
  feed.replaceChildren(...(state.turns.length ? state.turns.flatMap(renderTurn) : [welcome()]));
  feed.scrollTop = state.turns.length ? feed.scrollHeight : 0;
  if (state.turns.at(-1)?.review_goal || state.turns.at(-1)?.execution_issues?.length || state.turns.at(-1)?.receipts.some(r=>r.result.readiness))
    feed.querySelector("article.answer:last-child")?.scrollIntoView({block:"start"});
  if (state.transportFailure) {
    const problem=state.transportFailure;
    const info=disclosure("证据与声明 · 未取得本轮回执",note(problem.reason,"diagnostic"),
      note("此提示仅保存在当前页面。请先核对会话记录，确认未完成后再重试。","fine"));
    info.open=true;info.className="timeline";
    feed.append(el("div","user",problem.message),el("article","answer",tag("请求未完成","warn"),info));
    feed.scrollTop=feed.scrollHeight;
  }
}
function syncContext(t) {
  state.tab = t.active_tab_hint || state.tab;
  if (t.route_kind==="agentic_v5_3") return;
  const advice=t.review_goal && t.verification.ok && t.receipts.find(r=>r.tool_name===reviewTool)?.result;
  if (advice && advice.parameter_version===state.meta.parameter_version) {
    state.libraryPage=null;
    state.previewFromChat=false;
    state.libraryChoice={horizon:advice.horizon,metric:advice.metric,route_id:advice.route_id,strategy:advice.strategy,
      decay_model:advice.decay_model,investment_yuan:advice.investment_yuan};
    state.libraryFilters={};
  }
  const regional = regionalResult(t);
  if (regional && !showReceiptPlot(regional)) {
    const scope = regional.scope;
    state.tab = "region";
    state.area = {as_of_year:regional.as_of_year,route_id:scope.route_id || scope.route_ids?.[0],
      segment_id:scope.segment_id || scope.segment_ids?.[0],region:scope.region,direction_code:scope.direction_code};
    state.areaScenario = regional.envelope?.[0]?.scenario || "medium";
    if (regional.decay_model) state.decayModel=regional.decay_model;
    state.currentReview = false;
  }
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
async function send(message,goal=null,resume=null,parameters=null) {
  if (busy || !state.sid || !message.trim()) return;
  const s = state, profile = $("profile").value;
  s.transportFailure=null;
  const mode = capabilities.profiles[profile].mode || "live";
  setBusy(true);
  sidebar(false);
  showView("dialogue");
  if (!resume) $("message").value = "";
  thinking.trace({stage:parameters?"正在保存人工确认的参数…":"正在准备本轮任务…"});
  $("feed").querySelector(".welcome")?.remove();
  const waiting=loading(goal?"正在核对分析目标和项目版本…":"正在准备回答…");
  waiting.setAttribute("role","status");
  $("feed").append(el("div", "user", message), waiting);
  $("feed").scrollTop = $("feed").scrollHeight;
  let progress;
  async function updateProgress() {
    if (!waiting.isConnected) return;
    const run=await api(sessionURL("/decision-status")).catch(()=>null);
    if (!waiting.isConnected || state!==s) return;
    if (run?.stage) waiting.textContent=run.stage;
    if (run?.steps?.length) thinking.trace(run);
    progress=setTimeout(updateProgress,650);
  }
  try {
    if (parameters) {
      const meta=await api(projectURL("parameters"),{expected_version:s.meta.parameter_version,parameters});
      if (state!==s) return;
      updateProjectParameters(s,meta,false);
    }
    const request = resume?{...resume,expected_version:s.meta.parameter_version}:{message,profile,mode};
    if (resume && mode==="offline") request.mode=mode;
    if (goal) Object.assign(request,{review_goal:goal,expected_version:s.meta.parameter_version});
    if (!$("thinking-toggle").hidden || s.meta.data_source==="project_parquet") progress=setTimeout(updateProgress,350);
    const t = await api(sessionURL(resume?"/hitl/resume":"/chat"), request);
    if (state !== s) return;
    s.turns.push(t);
    syncMission(s,t);
    s.latest = t.latest_plan_id;
    if (t.invalidated.length || t.plan_events.length) s.edits = s.solveResult = null;
    s.constraints = t.constraints;
    if (t.plan_events.length) {
      s.plan = s.latest;
      s.ledger = "01";
      s.compare = null;
      s.useParameterBudget=false;
      try { s.catalog = await view("plans"); }
      catch { toast("本轮已完成，方案目录刷新失败。请重新打开会话查看。"); }
    }
    syncContext(t);
    constraints();
    ++revision;
    $("bench").replaceChildren();
  } catch (error) {
    if (!resume) $("message").value = message;
    const reason=error.status===429 ? "模型调用额度已用完，未自动切换模式。可主动选择 Offline 后重试。" :
      error.status ? error.message : "未收到服务响应，请检查工作台连接。系统未自动重发请求。";
    s.transportFailure={message,reason};
  } finally {
    clearTimeout(progress);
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
    const mark = svgNode("svg",{class:"key",viewBox:"0 0 10 10","aria-hidden":"true"});
    mark.append(svgNode("rect",{width:10,height:10,rx:3,fill:color}));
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
  const regional = ["regional_markov","regional_curves"].includes(data.model_source);
  const rows = regional ? [] : data.envelope || [];
  return el("div", "", badges(data), metrics([[`${a.as_of_year} 实测 PCI`, number(a.pci_standard_t,2)],
    [`${a.target_year} 中位数`, number(a.pci_standard_q50,2)], ["共形区间", `${number(a.pci_standard_conformal_lo,2)} – ${number(a.pci_standard_conformal_hi,2)}`],
    [`低于 ${a.tau_crit} 的概率`, percent(a.pci_standard_prob_lt_threshold_cdf)]]),
    a.input_mode === "pci_fallback" && note("辅助指标不全，仅提供 PCI 预测，PQI 留空。"),
    a.ood_warning_level && a.ood_warning_level !== "NORMAL" && note(`外推风险 · ${a.ood_warning_level}，需结合本地检测复核。`,"diagnostic"),
    rows.length ? disclosure(`五年规划情景 · ${label(growthScenarios,rows[0].scenario)}（年交通增长率 ${percent(rows[0].traffic_growth)}）`, table(["年份","PCI 期望值","敏感性范围","预警概率"], rows.map(r =>
      [r.target_year,number(r.pci_stabilized_ipcw,2),`${number(r.pci_min,2)} – ${number(r.pci_max,2)}`,percent(r.risk_stabilized_ipcw)])),
      note("不同删失处理方法形成敏感性范围。每年的期望值与年度预测中位数独立计算。","fine")) :
    note(regional ? "次年中位数由年度模型独立估计，与规划衰减模型的口径不同。" : data.notice || "仅有次年预测。","fine"),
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
  const supported = d.treatment_catalog.filter(c=>c.evidence_tier!=="insufficient_empirical_evidence").length;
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
    el("div","flex",note(`本诊断收录 ${d.treatment_catalog.length} 项工法，其中 ${supported} 项有足够的历史工程记录绘制养护曲线。地区项目另按工法参数试算。`,"fine"),
      button("查看养护对策库",()=>openTab("methods"),"link","book")),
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
  const regional = s.meta.data_source==="project_parquet";
  const params={segment_id:s.segment,scenario,decay_model:s.decayModel};
  return Promise.all([view("forecast",{route_id:s.route,...params}),
    s.meta.project_id === ROAD ? view("forecast_v3_2",{segment_id:s.segment, scenario,
      treatment_id:s.treatment, treatment_year:s.treatment ? s.year || 2027 : null, timing:s.timing || "pre_inspection"})
      .catch(e=>({notice:e.message})) : null,
    regional ? view("interventions",{...params,year:s.interventionYear}) : null,
    regional ? methods.book(s) : null]);
}

async function corridorTab(s, version) {
  const forecast = s.tab === "forecast";
  if (!currentRoutes(s.meta).includes(s.route)) {
    s.route = currentRoutes(s.meta)[0];
    s.segment = null;
  }
  if (!s.strip || s.strip.route_id !== s.route || s.strip.plan_id !== s.plan) {
    const strip = await view("strip_map",{route_id:s.route, plan_id:s.plan});
    if (version !== revision) return;
    s.strip = strip;
  }
  const {corridors,units,notice} = s.strip;
  const picked = units.find(u=>u.segment_id===s.segment);
  const dirs = [...new Set(corridors.map(c=>c.direction))];
  s.direction = picked ? picked.direction : dirs.includes(s.direction) ? s.direction : dirs[0];
  const lanes = corridors.filter(c=>c.direction===s.direction).map(c=>c.lane);
  s.lane = picked ? picked.lane : lanes.includes(s.lane) ? s.lane : lanes[0];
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
  if (forecast) {
    const strip=stripChart(s,shown,i);
    const caption=note(`${shown.length} 个单元 · ${notice || "点击图中单元切换，空白区间未覆盖。"}`,"caption-line");
    if (s.meta.data_source==="project_parquet") {
      const overview=disclosure("查看路线分布 · "+number(shown.length)+" 个评定单元",strip,caption);
      overview.open=!!s.exposeStrip;
      overview.ontoggle=()=>{if(overview.isConnected)s.exposeStrip=overview.open;};
      const picker=select("assessment-unit","评定单元",shown.map(x=>[x.segment_id,extent(x)+" · PCI "+number(x.pci_standard_t,2)]),s.segment,changeUnit);
      controls.append(picker);
      controls.classList.add("unit-filters");
      top.append(overview);
    } else top.append(strip,caption);
  }
  top.append(el("div","unit-band",el("div","",el("b","",extent(u)),el("small","",
    [`PCI ${number(u.pci_standard_t,2)}`,u.treatment_name,u.safety_recheck && "安全复核"].filter(Boolean).join(" · "))),
    move("上一单元",-1),move("下一单元",1),button("单元详情",()=>inspect(u.segment_id),"","arrow")));
  if (!$("tab-region").hidden) top.append(button("评价这个单元并查看地区资料",()=>{
    s.area = {route_id:s.route,segment_id:s.segment,as_of_year:s.meta.years.at(-1)};
    return openTab("region");
  },"link","pin"));
  const waiting = loading(forecast ? "正在读取预测分布与情景轨迹…" : "正在复核规范与待测字段…");
  $("bench").append(waiting);
  if (!forecast) {
    $("bench").append(voiPanel(s));
    const unit = await view("unit/"+enc(s.segment),{plan_id:s.plan});
    if (version === revision) waiting.replaceWith(panel("book","工法筛查与补测依据",matrix(unit.rules)));
    return;
  }
  const [data, preview, trial, book] = await forecastViews(s);
  if (version !== revision) return;
  const output = [panel("chart","次年路况预测",annual(data))];
  if (data.annual_observations) output.unshift(panel("chart","历年实测与五年 PCI 预测",projectionView(data,s)));
  if (preview) output.unshift(diagnostic(s,preview));
  if (trial) output.unshift(methods.compare(s,trial,book));
  waiting.replaceWith(...output);
}

const weights = [["W_ordinal","序权"],["W_uniform","均匀权重"],["W_interval","区间权重"]];
function checks(name, title, entries, chosen) {
  return el("fieldset","",el("legend","",title),el("div","choices",entries.map(([id,text])=>el("label","",
    Object.assign(el("input"),{type:"checkbox",name,value:id,checked:chosen?.includes(id) || false}), text))));
}
function solvePanel(s) {
  const c = {...s.constraints,...s.edits};
  const configured=s.meta.parameters?.budget_yuan;
  const amount=Object.hasOwn(s.edits || {},"budget_yuan") ? s.edits.budget_yuan :
    s.useParameterBudget ? configured : c.budget_yuan ?? configured;
  const budget = amount != null ? amount/10000 : s.meta.project_id===ROAD ? 473 : null;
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
      s.useParameterBudget = false;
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
          row.route_id ? button([row.route_id,row.direction,row.lane||"路段级",extent(row)].join(" · "),()=>inspect(row.segment_id),"link") :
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

function projectionView(data, s) {
  const rows = data.envelope, hist = data.annual_observations, support = data.history_support;
  const latest = hist.at(-1), last = rows.at(-1);
  const block = el("div","region-plot");
  if (data.model_name) block.append(el("div","tagline",tag(data.model_name,"mode"),tag("起报 "+data.as_of_year+" 年")));
  if (support.calibration?.length) block.append(disclosure("模型参数和拟合样本 · JTG 5421—2018 附录 C",
    note("按同路面、同等级的相邻年实测配对估计。缺少同级配对时合并同路面等级。回升按零损耗处理。系数来自项目数据。","fine"),
    data.decay_model==="piecewise" && note("项目分段点为 100、90、80、70、30。下表为各段年损耗分值，空段沿用该组均值。","fine"),
    data.decay_model==="modified_s" && note("本次修正 S 曲线采用 100 分上限与 30 分下限。低于下限的实测值原样保留。","fine"),
    table(["路面","技术等级","配对","回升","拟合参数"],support.calibration.map(x=>[
      importedValue("pavement_type",x.pavement_type),importedValue("highway_grade",x.highway_grade)+(x.pooled_grades?" · 合并等级":""),
      number(x.pairs),number(x.increase_pairs),x.rates ? x.rates.map(v=>number(v,3)).join(" / ") : "a₁ = "+number(x.a1,6)]))));
  const years = support.series_years || support.observed_years;
  const filled = data.annual_interpolations || [];
  const audit = table(["年份","实测单元","实测 PCI 均值","插值单元","插值 PCI 均值",...(latest.source_locator ? ["原表位置"] : [])],
    years.map(y=>{
      const point = hist.find(h=>h.year===y);
      const fill = filled.find(h=>h.year===y);
      return [y,point ? number(point.unit_count) : "无同口径记录",number(point?.pci_mean,2),
        number(fill?.unit_count || 0),number(fill?.pci_mean,2),
        ...(latest.source_locator ? [point?.source_locator] : [])];
    }));
  if (last) {
    const base=data.projection_baseline ?? latest.pci_mean, count=support.projected_units ?? data.unit_count;
    block.append(metrics([[`${latest.year} 同口径起点`,number(base,2)],[`${last.target_year} 预测均值`,number(last.pci_stabilized_ipcw,2)],
      ["预计下降",number(last.drop_points,2)+" 分"],["可预测 / 起报单元",number(count)+" / "+number(data.unit_count)]]));
    if (data.unit_count===1 && !support.current_with_history)
      block.append(note("当前单元只有起报年同口径实测。曲线由本项目的其他同档样本外推，不能视为该单元历年趋势。","diagnostic"));
    else if (support.routes_without_training) block.append(note("其中 "+number(support.routes_without_training)+" 条路线缺少自身训练配对，采用项目样本外推。","diagnostic"));
    const band=support.lowest_band;
    if (support.low_origins && band?.annual_loss!=null) block.append(note("PCI 低于 "+number(band.boundary,2)+" 分的起报单元采用项目同档 "+number(band.training_pairs)+" 对训练记录，年损失比例约 "+number(100*band.annual_loss,2)+"%。回升按零损失计。","scenario-note"));
    const lo = Math.max(0,Math.floor(Math.min(base,...hist.map(h=>h.pci_mean),...rows.map(r=>r.pci_min))/5)*5-5);
    const hi = Math.min(100,Math.ceil(Math.max(base,...hist.map(h=>h.pci_mean),...rows.map(r=>r.pci_max))/5)*5+5);
    const svg = chart(196,"历年 PCI 实测均值与无新增养护情景预测");
    const x = scale(years[0],last.target_year,70,592), y = scale(lo,hi,157,14);
    grid(svg,lo,hi,y);
    const edge = k=>rows.map(r=>`${x(r.target_year)},${y(r[k])}`);
    const start = `${x(latest.year)},${y(base)}`;
    svg.append(svgNode("polygon",{points:[start,...edge("pci_min"),...edge("pci_max").reverse()].join(" "),fill:"#cce4ee"}),
      svgNode("polyline",{points:[start,...edge("pci_stabilized_ipcw")].join(" "),fill:"none",stroke:blue,"stroke-width":2.6}));
    const singleGaps = data.unit_count===1 && latest.source_locator ? filled : [];
    const points = [...hist.map(h=>[h.year,h.year===latest.year ? base : h.pci_mean,teal]),
      ...singleGaps.map(h=>[h.year,h.pci_mean,"#ad691e"]),...rows.map(r=>[r.target_year,r.pci_stabilized_ipcw,blue])];
    const step = Math.max(1,Math.ceil((last.target_year-years[0])/10));
    for (let yr=last.target_year;yr>=years[0];yr-=step) svg.append(txt(x(yr),181,yr));
    for (const [yr,pci,color] of points) {
      const point = svgNode("circle",{cx:x(yr),cy:y(pci),r:4.3,fill:color,stroke:"white","stroke-width":1.3});
      point.append(svgNode("title",{},`${yr} 年 · ${number(pci,2)}`+(color==="#ad691e"?" · 线性插值":"")));
      svg.append(point);
      if (yr===latest.year || yr===last.target_year) svg.append(txt(x(yr),y(pci)-10,number(pci,2)));
    }
    block.append(legend([["实测均值",teal],...(singleGaps.length?[["线性插值","#ad691e"]]:[]),["无新增养护 · 期望均值",blue],["删失处理敏感性范围","#cce4ee"]]),svg);
    block.append(table(["预测年份","PCI 期望均值","敏感性范围","较起报年下降"],rows.map(r=>[
      r.target_year,number(r.pci_stabilized_ipcw,2),number(r.pci_min,2)+" – "+number(r.pci_max,2),number(r.drop_points,2)+" 分"])));
    const excluded = support.surface_changes ? `已剔除 ${number(support.surface_changes)} 对路面类型变化的记录，` : "";
    block.append(note(`当前范围的 ${number(data.unit_count)} 个起报单元中，${number(support.current_with_history)} 个有更早记录，`+
      `${number(support.current_all_years)} 个在全部 ${support.observed_years.length} 个实测年份均有记录。${excluded}项目有 ${number(support.measured_pairs ?? support.eligible_pairs)} 对相邻年实测，${number(support.interpolated_pairs || 0)} 对年度转移含插值。本范围共 ${number(support.scope_pairs)} 对可用转移。`,"scenario-note"));
  }
  block.append(note(data.projection_note,last ? "fine" : "diagnostic"),
    note("历史点按各年有效单元等权计算，起点与降幅仅使用有预测支持的单元。阴影是缺测处理敏感性范围，不是置信区间。","fine"),
    disclosure("历年实测、插值与样本量",audit));
  if (data.rapid_decay.length && data.unit_count>1) block.append(disclosure("查看期末预计降幅靠前的单元",
    table(["路线","方向","位置","预计降幅"],data.rapid_decay.map(r=>[routeName(r.route_id),r.direction_code,
      scopedUnit(s,r,data.as_of_year),number(r.drop_points,2)+" 分"]))));
  return block;
}
function scopedUnit(s, row, year) {
  return button(extent(row),()=>{
    if ($("drawer").open) $("drawer").close();
    s.area = {route_id:row.route_id,segment_id:row.segment_id,as_of_year:year};
    return openTab("region");
  },"link");
}
function conditionView(data,s) {
  if (!data.unit_count) return note("该范围在所选年份没有检测记录。可切换年份或放宽路线、政区和方向。","diagnostic");
  const stats = [["检测单元",number(data.unit_count)],["覆盖路线",number(data.route_count)]];
  for (const k of ["PQI","PCI","RQI"]) if (data.indicators[k]) stats.push([k+" 均值",number(data.indicators[k].mean,2)]);
  const block = el("div","region-summary",metrics(stats),planning.rates(data.quality_rates),methods.damage(s,data));
  const gradeRows = Object.entries(data.grades);
  if (gradeRows.length) block.append(table(["原表分级","优","良","中","次","差","次差占比"],gradeRows.map(([code,g])=>
    [code,...["优","良","中","次","差"].map(k=>number(g.original_counts[k] || 0)),percent(g.poor_share)])));
  block.append(note("各项均值按有效检测单元等权计算，分级沿用原表。点击位置可查看该单元的历年记录。","fine"),
    disclosure("指标、缺测与数据来源",table(["指标","有效","缺测","均值","中位数"],Object.entries(data.indicators)
      .map(([key,v])=>[key,number(v.count),number(v.missing),number(v.mean,2),number(v.median,2)])),
      note([s.meta.source_file,...data.source_sheets].filter(Boolean).join(" · "),"fine"),
      data.directions.length>0 && table(["方向","单元数","PCI 均值"],data.directions.map(d=>[d.direction,number(d.count),number(d.pci_mean,2)]))),
    disclosure(data.unit_count===1 ? "单元实测值与原表位置" : "优先核对低分单元 · 按实测 PCI 升序",
      table(["路线","方向","位置","PCI","原表位置"],data.lowest.map(r=>[routeName(r.route_id),r.direction_code,
        scopedUnit(s,r,data.as_of_year),number(r.pci_standard_t,2),r.source_locator]))));
  if (data.source_fields?.length) block.append(disclosure(`${data.as_of_year} 年原表字段与导入值`,
    note(data.lowest[0].source_locator,"fine"),
    table(["原列名","匹配字段","导入值"],data.source_fields.map(f=>[f.column,f.label,importedValue(f.field,f.value)]))));
  if (data.materials.length) {
    block.append(el("h4","minor-title",`养护需求核查 · 匹配 ${data.materials.length} 份资料`));
    const cards = data.materials.map(m=>{
      const u = m.check_unit;
      return el("article","material-evidence",
        el("div","flex",tag(m.topic),el("b","",m.filename),
          Math.max(m.source_year,m.available_year)>data.as_of_year && tag("检测后资料","warn")),note(materialScope(m),"fine"),
        note(m.measured ? `覆盖 ${number(m.scope_count)} 个单元，其中 ${number(m.measured)} 个有 ${m.indicator} 实测值，均值为 ${number(m.mean,2)} 分。` :
          `覆盖 ${number(m.scope_count)} 个单元，缺少 ${m.indicator} 实测值。`,"evidence-measure"),
        u && el("div","flex","低分位置",routeName(u.route_id),u.direction_code,u.lane_code,
          scopedUnit(s,u,data.as_of_year),m.indicator+" "+number(u.score,2)+" 分"),
        note(m.review,"review"),excerpt(m.passage),download("查看原件",projectURL("materials/"+enc(m.id))));
    });
    block.append(cards[0]);
    if (cards.length>1) block.append(disclosure(`查看其余 ${cards.length-1} 份资料与核查位置`,...cards.slice(1)));
  } else block.append(note("没有匹配该年份和范围的地区资料。可添加气候、交通、养护、巡查、地方规范或资金资料。","notice"));
  return block;
}
function materialScope(m) {
  return [[m.region,m.route_id && routeName(m.route_id),m.segment_id].filter(Boolean).join(" · ") || "全项目",
    m.source_year && m.source_year+" 年成文",m.available_year ? m.available_year+" 年起可用" : "可用年份未知，仅供当前参考"].filter(Boolean).join(" · ");
}
function excerpt(hit) {
  return el("blockquote","source-excerpt",el("small","",hit.locator,hit.ocr && " · 图片识别，需核对"),hit.excerpt);
}
function addMaterial(s,library) {
  const files = Object.assign(el("input"),{type:"file",multiple:true,
    accept:".pdf,.docx,.txt,.md,.png,.jpg,.jpeg,.webp,.tif,.tiff,.heic"});
  const text = Object.assign(el("textarea"),{rows:5,maxLength:4000,
    placeholder:"粘贴一段地区资料，或补充照片的拍摄位置、日期与观察到的病害。"});
  const name = Object.assign(el("input"),{type:"text",maxLength:100,placeholder:"例如 春融期巡查记录"});
  const submit = el("button","primary","保存并分析");
  const msg = el("div","fine");
  msg.setAttribute("role","status");
  const unit = Object.assign(el("input"),{type:"checkbox",checked:!!s.area.segment_id});
  const form = el("form","material-form",select("material-kind","资料类别",Object.entries(library.topics),"inspection"),
    el("div","grid",select("material-route","适用路线",[["","全部路线"],...routes(true)],s.area.route_id),
      library.regions.length>0 && select("material-region","适用政区",[["","全部政区"],...library.regions.map(n=>[n,n])],s.area.region)),
    s.area.segment_id && el("label","v32-toggle",unit,"仅适用于当前单元 "+s.area.segment_id),
    el("div","grid",input("source_year","成文或拍摄年份",null,{min:1900,max:2100,step:1,placeholder:"选填"}),
      input("available_year","实际可用年份",null,{min:1900,max:2100,step:1,placeholder:"选填"})),
    note("回看历史只引用当年已可用的资料。可用年份不明的资料仅供当前参考。检测后新增的资料可在最新检测年勾选复核。","fine"),
    el("label","file-box",icon("upload"),el("strong","","选择一份或多份资料"),"支持 PDF、Word 文档（.docx）、TXT、Markdown 和图片",files),
    el("label","","文字标题（只粘贴文字时使用）",name),el("label","","资料正文或附件说明",text),
    note("文件和识别文字仅在本机处理。照片会识别文字，病害类型和位置请填写在说明中。多个附件共用本次分类与范围。","fine"),
    msg,submit);
  files.onchange = ()=>{ name.parentElement.hidden=!!files.files.length; };
  drawer("添加地区资料",form);
  form.onsubmit = async e=>{
    e.preventDefault();
    const batch = [...files.files], noteText = text.value.trim();
    if (!batch.length && !noteText) { msg.textContent = "请选择文件或填写正文。"; return; }
    const scope = {kind:$("material-kind").value,route_id:$("material-route").value || null,
      region:$("material-region")?.value || null,segment_id:unit.checked ? s.area.segment_id : null,
      source_year:form.elements.source_year.valueAsNumber || null,available_year:form.elements.available_year.valueAsNumber || null,
      note:batch.length ? noteText : ""};
    if (!batch.length) batch.push(new File([noteText],(name.value.trim() || library.topics[scope.kind])+".txt",{type:"text/plain"}));
    const url = projectURL("materials"), errors = [];
    form.inert = true;
    for (const [i,file] of batch.entries()) {
      msg.textContent = `本机正在读取 ${i+1}/${batch.length} · ${file.name}`;
      const data = new FormData();
      data.append("scope",JSON.stringify(scope));
      data.append("file",file);
      try { await api(url,data); }
      catch (err) { errors.push(file.name+" · "+err.message); }
    }
    form.inert = false;
    if (state!==s) return;
    const saved = batch.length-errors.length;
    if (errors.length) {
      msg.replaceChildren(note(`已保存 ${saved} 份，以下资料需核对。`,"fine"),...errors.map(t=>note(t,"error")));
      if (saved) files.value="";
    } else {
      if (form.isConnected) $("drawer").close();
      toast(`已保存 ${saved} 份地区资料。`);
    }
    if (saved && s.tab==="region" && !$("science").hidden) await openTab("region",false);
  };
}
function materialLibrary(s,library) {
  const box = panel("folder","地区资料库",note("资料保存在当前项目本机目录，可检索原文。核查建议按资料分类和适用范围生成，地方条款与资金安排需确认后另行采用。","fine"));
  const search = Object.assign(el("input"),{type:"search",placeholder:"搜索文件名或原文，如冻融、车辙、投资",maxLength:150});
  search.setAttribute("aria-label","搜索地区资料");
  const form = el("form","material-search",search,el("button","","搜索"));
  const list = el("div","material-list");
  box.append(form,list);
  function show(items) {
    list.replaceChildren(...items.map(m=>{
      const url = projectURL("materials/"+enc(m.id));
      const toggle = button(m.active ? "停用" : "恢复使用",async()=>{
        toggle.disabled = true;
        try {
          await api(url+"/active?active="+(!m.active),{});
          if (state===s) await openTab("region",false);
        } finally { toggle.disabled = false; }
      });
      return el("article","material-entry",el("div","flex",tag(library.topics[m.kind]),el("b","",m.filename),
        !m.active && tag("已停用","warn"),m.ocr && tag("含识别文字","warn")),note(materialScope(m),"fine"),
        ...m.hits.map(excerpt),el("div","flex",download("下载原件",url),toggle,disclosure("文件摘要",el("code","",m.sha256))));
    }));
    if (!items.length) list.append(note(library.items.length ? "没有找到相关原文。" : "还没有地区资料，可上传文件或粘贴文字。","fine"));
  }
  form.onsubmit = async e=>{
    e.preventDefault();
    const q = search.value;
    try {
      const result = await view("materials",{q});
      if (q===search.value) show(result.items);
    } catch (err) { list.replaceChildren(note(err.message,"error")); }
  };
  search.onsearch = ()=>{ if (!search.value) show(library.items); };
  box.querySelector(".head").append(button("添加资料",()=>addMaterial(s,library),"","plus"));
  show(library.items);
  return box;
}

async function comparePriorYear(s, through) {
  const wait=loading("按上一年截断项目记录，重新计算下一年情景…");
  drawer("回看上一年预测 · 全项目",wait);
  try {
    const d=await api(projectURL("hindcast",{through,decay_model:s.decayModel,compare_models:true}));
    if (s!==state || !wait.isConnected || !$("drawer").open) return;
    const body=el("div","stack",note(d.model_name+" · 仅用截至 "+d.origin+" 年的检测记录建模，与 "+through+" 年实测对照。全项目统计，未按当前路线筛选。"));
    if (d.reason) body.append(note(d.reason,"diagnostic"));
    if (d.rows.length) {
      const row=d.rows[0], diff=row.mae-row.unchanged_mae;
      body.append(metrics([["上一年实测",number(d.origin_units)],["可预测",number(d.projected_units)],
        ["有实测对照",number(d.matched_units)],["实测回升",number(row.increased_percent,1)+"%"]]),
        note("相对直接沿用上一年 PCI，模型的平均绝对误差"+(Math.abs(diff)<.005?"基本相同":(diff>0?"高 ":"低 ")+number(Math.abs(diff),2)+" 分")+"。",diff>.005?"diagnostic":"notice"),
        table(["范围","配对数","预测均值","实测均值","平均偏差","平均绝对误差","RMSE","R²","沿用上年误差","回升占比"],d.rows.map(x=>
          [x.group,number(x.count),number(x.predicted,2),number(x.observed,2),number(x.bias,2),number(x.mae,2),number(x.rmse,2),number(x.r2,3),number(x.unchanged_mae,2),number(x.increased_percent,1)+"%"])),
        note("平均偏差按预测减实测计算。RMSE 是均方根误差，误差单位为 PCI 分。R² 为负时，预测的平方误差大于用本期实测均值作常数预测的误差。回看只用实测作对照。","fine"));
    }
    if (d.comparison?.length) {
      body.append(el("h4","minor-title","同一批单元的模型对比"),
        note("仅比较各可用模型都有预测及次年实测的 "+number(d.comparison[0].count)+" 个单元。误差单位为 PCI 分，结果不自动改变项目模型。","fine"),
        table(["模型","预测均值","平均偏差","平均绝对误差","RMSE","R²"],d.comparison.map(r=>[
          r.model===d.decay_model ? tag(r.name+" · 当前","verified") : r.name,
          number(r.predicted,2),number(r.bias,2),number(r.mae,2),number(r.rmse,2),number(r.r2,3)])));
    }
    if (d.missing_models?.length) body.append(note("缺少可用训练配对的模型　"+d.missing_models.join("、"),"fine"));
    body.append(note(d.note,"fine"));
    wait.replaceWith(body);
  } catch(e) { wait.replaceWith(note(e.message,"error")); }
}

async function interpolationView(s, area) {
  const filters={route_id:area.route_id,segment_id:area.segment_id,through:area.as_of_year};
  const data=await api(projectURL("interpolations",filters));
  if (s!==state || s.area!==area) return;
  drawer("线性插值核对 · 截至 "+area.as_of_year+" 年",
    note(data.note,"fine"),
    note((area.route_id || "全项目")+(area.segment_id?" · "+area.segment_id:"")+" · 按路线或单元统计，未按政区或方向筛选。","fine"),
    metrics([["补值总数",number(data.cells)],["其中整年缺行",number(data.missing_rows)+" 个单元年度"]]),
    data.cells ? table(["技术指标","插值数量"],Object.entries(data.fields).map(([k,n])=>[data.labels[k],number(n)])) :
      note("截至所选年份，没有前后两年均有实测的单年缺口。","diagnostic"),
    data.cells>0 && download("下载全部插值及原表位置",projectURL("interpolations",{...filters,download:true})),
    data.cells>0 && el("section","",el("h3","","按前后实测复核 · 前 "+data.examples.length+" 项"),
      data.examples.map(x=>el("article","",el("b","",x.route_id+" · "+x.segment_id+" · "+data.labels[x.field]),
        note(x.as_of_year+" 年 = ("+number(x.left_value,4)+" + "+number(x.right_value,4)+") ÷ 2 ≈ "+number(x.value,4)),
        note(x.left_year+" 年 · "+[x.left_source,x.left_column].filter(Boolean).join(" · "),"fine"),
        note(x.right_year+" 年 · "+[x.right_source,x.right_column].filter(Boolean).join(" · "),"fine"),
        note(x.missing_row?"中间年缺少该单元记录":"中间年原位置 · "+[x.source_locator,x.source_column].filter(Boolean).join(" · "),"fine")))));
}

async function regionTab(s, version) {
  const area = s.area ||= {as_of_year:s.meta.years.at(-1)};
  const latest = area.as_of_year===s.meta.years.at(-1);
  const [library, data] = await Promise.all([view("materials"),view("assessment",{...area,current_review:latest && s.currentReview || null})]);
  if (version !== revision) return;
  const refresh = (key,value) => {
    area[key] = value;
    if (key==="as_of_year") s.currentReview=false;
    else delete area.segment_id;
    openTab("region",false);
  };
  const controls = el("div","grid area-filters",
    select("area-year","检测年份",[...new Set([area.as_of_year,...s.meta.years])].sort((a,b)=>b-a)
      .map(y=>[y,y+" 年"+(s.meta.years.includes(y) ? "" : " · 无记录")]),area.as_of_year,v=>refresh("as_of_year",+v)),
    select("area-road","路线",[["","全部路线"],...routes(true)],area.route_id,v=>refresh("route_id",v)),
    library.regions.length>0 && select("area-region","政区（原表）",[["","全部政区"],...library.regions.map(n=>[n,n])],area.region,v=>refresh("region",v)),
    library.directions.length>0 && select("area-dir","方向",[["","全部方向"],...library.directions.map(n=>[n,n])],area.direction_code,v=>refresh("direction_code",v)));
  const action = button("添加地区资料",()=>addMaterial(s,library),"primary","upload");
  const summary = panel("database","实测路况",controls);
  summary.querySelector(".head").append(el("div","flex",action,button("自主决策",()=>
    review.setup({route_id:currentRoutes(s.meta).includes(area.route_id)?area.route_id:null}),"","spark")));
  if (area.segment_id) summary.append(el("div","flex",tag("单元 "+area.segment_id),button("清除单元限定",()=>refresh("segment_id",null),"link")));
  const plot = panel("chart","五年 PCI 衰退预测",loading("正在按起报年份拟合本项目的衰减模型…"));
  plot.querySelector(".head").append(select("area-model","衰减模型",decayModels,
    s.decayModel || s.meta.parameters.planning.decay_model,v=>{s.decayModel=v;openTab("region",false,"regional-forecast");}));
  plot.id = "regional-forecast";
  const sources = materialLibrary(s,library);
  summary.append(el("div","flex area-links",
    latest && area.segment_id && data.unit_count>0 && button("查看该单元养护前后曲线",()=>{
      s.route=data.lowest[0].route_id;s.segment=area.segment_id;s.strip=null;
      return openTab("forecast");
    },"link","chart"),
    data.unit_count>0 && button("查看五年预测",()=>plot.scrollIntoView({block:"start"}),"link","chart"),
    planningEnabled && s.meta.years.length>1 && button("核对线性插值",()=>interpolationView(s,area),"link","filter"),
    planningEnabled && s.meta.years.length>2 && button("回看上一年预测",()=>comparePriorYear(s,area.as_of_year),"link","chart"),
    button(`查看地区资料（${library.items.length}）`,()=>sources.scrollIntoView({block:"start"}),"link","folder")));
  if (latest && library.items.some(m=>m.active && Math.max(m.source_year,m.available_year)>area.as_of_year)) {
    const current = Object.assign(el("input"),{type:"checkbox",checked:!!s.currentReview});
    current.onchange = ()=>{s.currentReview=current.checked;openTab("region",false);};
    summary.append(el("label","v32-toggle",current,"复核时纳入检测后至今新增的资料"),
      note(`核查资料截至 ${data.review_year} 年。实测统计和预测仍以 ${area.as_of_year} 年为准。`,"fine"));
  }
  summary.append(conditionView(data,s));
  $("bench").replaceChildren(summary, ...(data.unit_count ? [plot] : []), sources);
  if (!data.unit_count) return;
  if (s.meta.years.length < 2) {
    plot.lastChild.replaceWith(note("当前项目只有一年检测记录。重新导入 Excel 时勾选多张年度表，可保留历年记录并估计五年衰退。"),
      button("导入多年度数据",showImport,"","upload"));
    return;
  }
  try {
    const d = await view("projection",{...area,scenario:s.areaScenario || "medium",decay_model:s.decayModel});
    if (version !== revision) return;
    plot.lastChild.replaceWith(projectionView(d,s));
    if (d.history_support.traffic_scenarios) plot.querySelector(".head").append(
      select("area-scenario","交通增长",Object.entries(growthScenarios),s.areaScenario || "medium",v=>{
        s.areaScenario=v; openTab("region",false);
      }));
  } catch (e) { if (version === revision) plot.lastChild.replaceWith(note(e.message,"diagnostic")); }
}

async function openTab(tab, reset = true, anchor = null) {
  const s = state, version = ++revision;
  const render = {region:regionTab, library:planning.tab, methods:methods.tab, forecast:corridorTab, knowledge:corridorTab, optimization:optimizationTab, compare:compareTab, ledgers:ledgersTab};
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
  if (!s.meta.unit_count && tab!=="methods") {
    $("bench").replaceChildren(...(tab==="knowledge" ? clauses(s) : []),
      el("div","empty",icon("database"),el("h3","","当前项目没有工程观测"),
        note("可先讨论养护原理、查阅规范，或导入本地检测表。","fine"),button("导入地区数据",showImport,"link","upload")));
    return;
  }
  const focusStrip = document.activeElement === $("strip");
  if (reset) {
    $("bench").replaceChildren(loading("正在读取项目资料…"));
    $("bench").scrollTop = 0;
  }
  try {
    await render[tab](s,version);
    if (version === revision) {
      if (anchor) $(anchor)?.scrollIntoView({block:"start"});
      else if (!reset && (tab!=="region" || !$("bench").scrollTop)) $("bench").scrollTop = scroll;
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
function mappingCheck(rows, year, profile) {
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
  const fromLocation = !fields.has("segment_id") && ["route_id","start_m","end_m"].every(k=>fields.has(k));
  const needsYear = !fields.has("as_of_year") && !dated.size;
  if (!fields.has("route_id")) errors.push("请匹配路线编码。");
  // An entire middle sheet can lack a PCI column. Confirmation checks the
  // selected years, locations and original endpoint scores together.
  if (!fields.has("pci_standard_t") && profile.sheet_names.length < 2) errors.push("请匹配标准 PCI。");
  if (!fields.has("segment_id") && !fromLocation) errors.push("请匹配单元编号，或补齐起点桩号和终点桩号。");
  if (needsYear && !year) errors.push("请填写检测年份或匹配年份列。");
  if (dated.size && fields.has("as_of_year")) errors.push("请在检测年份列和分年指标之间选择一种。");
  for (const key of dated) if (targets.has(key)) errors.push(`${targets.get(key).label} 同时有分年和未分年的列，请核对年份。`);
  const must=new Set(["route_id","as_of_year","pci_standard_t",...(fromLocation ?
    ["direction_code","start_m","end_m"] : ["segment_id"])]);
  for (const row of rows) {
    const bad=profile?.required_checks?.[row.col];
    if (!bad || bad.field!==row.key || !must.has(row.key)) continue;
    if (row.key==="pci_standard_t" && bad.gaps===bad.count && (profile.sheet_names.length>1 ||
        fields.has("as_of_year") || dated.size)) continue;
    duplicates.add(row.col);
    errors.push((profile.sheet_name ? "「"+profile.sheet_name+"」" : "")+"「"+row.label+"」缺失或无效 "+number(bad.count)+
      " 条，原表第 "+bad.rows.join("、")+" 行"+(bad.count>bad.rows.length ? "等" : "")+"。请补全后重新选表。");
  }
  return {fields,fromLocation,needsYear,errors,duplicates};
}
function sheetDraft(p) {
  const rows = p.profile.columns.map(col=>{
    const [key,year] = (Object.hasOwn(p.mapping,col) ? p.mapping[col] : "").split("@");
    return {col,key,year,label:col};
  });
  const check = mappingCheck(rows,p.profile.suggested_year,p.profile);
  const spec = {sheet_name:p.profile.sheet_name, mapping:p.mapping, unit_hints:p.unit_hints};
  if (check.needsYear) spec.as_of_year = p.profile.suggested_year;
  return {proposal:p,spec,invalid:!!check.errors.length};
}
function renderMapping(data, p, book) {
  const form = $("mapping"), info = p.profile, catalog = data.field_options;
  const byKey = new Map(catalog.map(opt=>[opt.key,opt]));
  const multi = info.sheet_names.length > 1;
  const name = info.sheet_name, names = info.sheet_names;
  book ||= {drafts:new Map([[name,sheetDraft(p)]]),selected:[name],overrides:"",purpose:"assessment"};
  const draft = book.drafts.get(name);
  const defaultName = p.file_path.replace(/\.[^.]+$/,"") + (multi && book.selected.length===1 ? "_" + name : "");
  const project = management.nameField(defaultName,{draft:book.project,onEdit:value=>{
    book.project=value;
    $("import-error").textContent="";
    create.disabled=!project.input.validity.valid || book.selected.some(mapIncomplete);
  }});
  const overrides = Object.assign(el("textarea"),{rows:4,placeholder:"{}",value:book.overrides});
  const progress = el("span","fine");
  progress.setAttribute("role","status");
  function changeSheets(chosen,focus) {
    const next = names.filter(n=>chosen.includes(n));
    if (!next.length) return;
    book.overrides = overrides.value;
    return importAction(form,"正在读取工作表…",async()=>{
      try {
        for (const [i,n] of next.entries()) {
          if (book.drafts.has(n)) continue;
          progress.textContent = `正在匹配 ${i+1}/${next.length} · ${n}`;
          const proposal = await api(query("/projects/preview_sheet"),{staging_token:data.staging_token,sheet_name:n});
          book.drafts.set(n,sheetDraft(proposal));
        }
        book.selected = next;
        const active = next.includes(focus) ? focus : next[0];
        renderMapping(data,book.drafts.get(active).proposal,book);
      } catch (err) {
        renderMapping(data,p,book);
        throw err;
      }
    });
  }
  const sheet = select("import-sheet","正在核对", (regionalEnabled ? book.selected : names).map(n=>[n,n]),name,
    n=>changeSheets(regionalEnabled ? book.selected : [n],n));
  sheet.hidden = !multi;
  const annualNames = names.filter(n=>/(?:19|20)\d{2}/.test(n));
  const merge = annualNames.length > 1 ? annualNames : names;
  const list = el("div","sheet-list");
  const selection = el("div","sheet-selection",
    el("div","flex",el("strong","",`合并导入 · 已选 ${book.selected.length} / ${names.length} 张`),
      button(annualNames.length>1 ? "全选年度表" : "全选工作表",()=>changeSheets(merge,name),"link","stack"),
      book.selected.length>1 && button("只选当前表",()=>changeSheets([name],name),"link"),progress),list);
  selection.hidden = !multi || !regionalEnabled;
  function mapIncomplete(n) {
    const entry=book.drafts.get(n);
    return entry.invalid || (book.selected.length===1 &&
      !Object.values(entry.spec.mapping).some(k=>k.split("@")[0]==="pci_standard_t"));
  }
  function sheetList() {
    list.replaceChildren(...names.map(n=>{
      const selected = book.selected.includes(n), item = book.drafts.get(n);
      const check = Object.assign(el("input"),{type:"checkbox",checked:selected,disabled:selected && book.selected.length===1});
      check.setAttribute("aria-label","合并 "+n);
      check.onchange = ()=>changeSheets(check.checked ? [...book.selected,n] : book.selected.filter(v=>v!==n),name);
      const edit = button(n,()=>changeSheets(selected ? book.selected : [...book.selected,n],n),"link");
      edit.title = "核对 "+n;
      edit.setAttribute("aria-pressed",String(n===name));
      const info = selected ? mapIncomplete(n) ? "待调整" : (item.spec.as_of_year ? item.spec.as_of_year+" 年" : "表内年份")+
        " · 跳过 "+(item.proposal.profile.columns.length-Object.keys(item.spec.mapping).length)+" 列" : "未选";
      return el("div",n===name ? "active" : "",check,el("div","",edit,el("small",selected && mapIncomplete(n) ? "warn" : "",info)));
    }));
  }
  const year = input("import-year",info.suggested_year ? "检测年份（表名建议）" : "整表检测年份",draft.spec.as_of_year,
    {id:"import-year",min:1900,max:2099,step:1,placeholder:"填写四位年份"});
  const grade = select("grade","默认公路等级",[["","不设置"],["expressway","高速公路"],["class_1","一级公路"],
    ["class_2","二级公路"],["class_3","三级公路"],["class_4","四级公路"]],draft.spec.highway_grade);
  const search = Object.assign(el("input"),{type:"search",placeholder:"查找原始列或中文字段",autocomplete:"off"});
  search.setAttribute("aria-label","筛选匹配表");
  const filter = el("select");
  filter.setAttribute("aria-label","按匹配状态筛选");
  const summary = el("strong"), feedback = el("div","map-feedback"), empty = note("未找到对应的列。","fine");
  feedback.setAttribute("role","status");
  const create = el("button","primary","确认匹配并创建项目");
  const purpose=select("import-purpose","导入用途",[["assessment","路况、预测与需求储备"],["portfolio","项目库排序与计价"]],book.purpose,
    v=>{book.purpose=v;refresh();});
  const requirements=el("div","fine");
  const preset=button("项目参数",()=>planning.edit(state,book,refresh),"","filter");
  const rows = info.columns.map(col=>{
    const [key,year] = (Object.hasOwn(draft.spec.mapping,col) ? draft.spec.mapping[col] : "").split("@");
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
      options(unit,units,unit.value || draft.spec.unit_hints[col] || p.unit_hints[col]);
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
    const checked = mappingCheck(rows,$("import-year").value,info);
    const width=book.parameters ? book.parameters.width_m : 3.75;
    preset.textContent=(book.parameters ? "已设置" : "设置或沿用参数")+" · "+(width==null ? "不估宽" : number(width,3)+" 米");
    requirements.textContent="必填路线、检测年份、标准 PCI 和单元编号（或起终点）。同一单元只缺中间一年时，自动用前后两年实测线性插值。端点缺失、连续缺年或无效数值不补。"+
      (book.purpose==="portfolio" ? "最新年需有起终点、技术等级和路面类型。高速、一级须分方向，有车道时按车道划分。保留原表区间，结构未知或宽度估算的单元可作网级试算。":
      "缺少计价字段仍可做路况分析与需求储备，未满足条件的单元不安排资金。");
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
    else notes.push("本表未匹配标准 PCI。仅在合并时有同单元前后一年实测值，才可补齐。");
    if (scales.size) notes.push(`里程按${[...scales].join("、")}读取。`);
    if (rows.some(r=>r.year) && rows.some(r=>!r.date.hidden && !r.year)) notes.push("未标年份的指标只计入最新一年。");
    if (info.duplicate_rows) notes.push(`原表有 ${number(info.duplicate_rows)} 行重复记录。`);
    if (info.conflicting_rows) notes.push(`初次匹配发现 ${number(info.conflicting_rows)} 行主键冲突。`);
    const mayFill=rows.filter(r=>r.key==="pci_standard_t" && info.required_checks?.[r.col]?.gaps);
    if (mayFill.length) notes.unshift("有 PCI 空缺，确认时检查前后年，无法插值的记录须补齐。");
    if (book.purpose==="portfolio") {
      const required=["direction_code","start_m","end_m","highway_grade","pavement_type"];
      const pending=["lane_code","structure_category"].filter(k=>!checked.fields.has(k) || rows.some(r=>r.key===k && info.required_checks?.[r.col]?.count));
      if (pending.length) notes.unshift(pending.map(k=>byKey.get(k).label).join("、")+"待核，仍可导入并参与需求排序。");
      const missing=required.filter(k=>!checked.fields.has(k) && !(k==="highway_grade" && $("grade").value));
      if (missing.length) notes.unshift("本表未匹配"+missing.map(k=>byKey.get(k).label).join("、")+"，若含最新年，须补全这些字段。");
    }
    feedback.textContent = (checked.errors.length ? checked.errors : notes).join("");
    feedback.classList.toggle("warn",checked.errors.length > 0);
    const spec = {sheet_name:name,mapping:Object.create(null),unit_hints:Object.create(null)};
    if (!year.hidden) spec.as_of_year = $("import-year").valueAsNumber;
    if (!grade.hidden && $("grade").value) spec.highway_grade = $("grade").value;
    for (const row of rows) {
      if (row.key) spec.mapping[row.col] = row.key + (row.year ? "@" + row.year : "");
      if (!row.unit.hidden) spec.unit_hints[row.col] = row.unit.value;
    }
    draft.spec = spec;
    draft.invalid = checked.errors.length > 0 || !$("import-year").validity.valid || rows.some(r=>!r.date.validity.valid);
    const pending = book.selected.filter(mapIncomplete);
    create.disabled = pending.length>0 || !project.input.validity.valid;
    create.textContent = book.selected.length>1 ? `合并 ${book.selected.length} 张表并创建项目` : "确认匹配并创建项目";
    if (multi && regionalEnabled) {
      sheetList();
      progress.textContent = pending.length ? "请核对标有“待调整”的工作表" :
        "共 "+number(book.selected.reduce((n,k)=>n+book.drafts.get(k).proposal.profile.row_count,0))+" 行 · 每张表独立匹配";
    }
    filterRows();
  }
  search.oninput = filter.onchange = () => { filterRows(); grid.scrollTop = 0; };
  for (const row of rows) row.unit.onchange = refresh;
  search.onkeydown = e => { if (e.key === "Enter") e.preventDefault(); };
  year.querySelector("input").oninput = refresh;
  grade.querySelector("select").onchange = refresh;
  form.replaceChildren(el("div","import-identity",project.box,
    el("div","map-file",el("h3","",p.file_path),`${number(info.row_count)} 行，${info.columns.length} 列`)),
    selection,planningEnabled && el("div","purpose-row",purpose,preset),planningEnabled && requirements,
    el("div","map-settings",sheet,year,grade),feedback,
    el("div","map-tools",summary,search,filter),grid,empty,
    disclosure("高级设置 · 自定义目录、寿命与来源",el("label","","项目参数 JSON",overrides)),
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
    const payload = {staging_token:data.staging_token,metadata_overrides:meta};
    if (planningEnabled) {
      payload.purpose=book.purpose;
      if (book.parameters) payload.parameters=book.parameters;
    }
    if (book.selected.length>1) payload.sheets = book.selected.map(n=>book.drafts.get(n).spec);
    else {
      const {mapping,sheet_name,...settings} = draft.spec;
      payload.mapping = mapping;
      if (sheet_name) meta.sheet_name=sheet_name;
      Object.assign(meta,settings);
    }
    payload.display_name=project.input.value.trim();
    let result;
    try {
      result = await api(query("/projects/confirm_mapping"),payload);
    } catch (err) {
      if (err.status!==409) throw err;
      projects=(await api(query("/projects"))).projects;
      create.disabled=!project.validate();
      $("onboard").scrollTop=0;
      return;
    }
    $("onboard").close();
    projects = (await api(query("/projects"))).projects;
    await chooseProject(result.project_id);
    if (result.years.length>1 && regionalEnabled) {
      toast(`已合并 ${result.years.length} 个实测年份、${number(result.history_coverage.observations)} 条记录。另有 ${number(result.history_coverage.interpolation?.cells || 0)} 项线性插值。`);
      await openTab("region");
    } else toast(`已导入 ${projectName(result)}，共 ${number(result.unit_count)} 个单元。`);
  });
}
importStep($("upload"),async()=>{
  const file = $("file").files[0];
  if (!file) return;
  const payload = new FormData();
  payload.append("file",file);
  const [data,inventory] = await Promise.all([api(query("/projects/upload"),payload),api(query("/projects"))]);
  projects = inventory.projects;
  if (!data.field_options) throw new Error("服务仍在使用旧版字段表，请重启 V5.3 工作台后重试。");
  renderMapping(data,data.proposal);
});
const thinking=thinkingPanelUI({$,el,button,tag,note,input,icon,table,disclosure,details,reference,tools,number,wan,
  state:()=>state,edit:()=>planning.edit(state),api,sessionURL,openTab,send});
$("profile").onchange = updateMode;
$("project").onchange = e => chooseProject(e.target.value);
$("sessions").onchange = e => chooseProject(state.meta.project_id,false,e.target.value);
$("new-session").onclick = () => chooseProject(state.meta.project_id,true);
$("import-button").onclick = showImport;
$("manage-projects").onclick = () => {sidebar(false); management.manage().catch(e=>toast(e.message));};
$("region-button").onclick = () => { sidebar(false); openTab("region"); };
$("parameter-button").onclick = () => { sidebar(false);planning.edit(state).catch(e=>toast(e.message)); };
$("library-button").onclick = () => { sidebar(false);openTab("library"); };
$("menu-button").onclick = () => sidebar(!$("sidebar").classList.contains("open"));
$("scrim").onclick = () => sidebar(false);
document.addEventListener("keydown",e=>{ if (e.key === "Escape") sidebar(false); });
all("[data-close]").forEach(b=>b.onclick=()=>b.closest("dialog").close());
all("[data-view]").forEach(b=>b.onclick=()=>b.dataset.view==="science" ? openTab(state.tab) : showView("dialogue"));
all("[data-tab]").forEach(b=>b.onclick=()=>openTab(b.dataset.tab));
$("tabs").onkeydown = e => {
  const tabs = all("[data-tab]:not([hidden])"), i = tabs.indexOf(document.activeElement);
  if (i<0 || !["ArrowRight","ArrowLeft","Home","End"].includes(e.key)) return;
  e.preventDefault();
  const next = e.key==="Home" ? 0 : e.key==="End" ? tabs.length-1 : (i+(e.key==="ArrowRight"?1:-1)+tabs.length)%tabs.length;
  tabs[next].focus();
  tabs[next].click();
};
$("task-toggle").onclick = () => {
  const field = $("message");
  field.focus();
  if (!$("task-menu").hidden) return dismissTasks();
  if (!field.value.trim()) field.value = "/";
  updateComposer();
};
$("task-list").onmousedown = e => e.preventDefault();
for (const event of ["pointerdown", "focusin"]) document.addEventListener(event, e => {
  if (!e.target.closest("#message, #task-menu, #task-toggle, #send")) closeTasks();
});
$("message").oninput = () => updateComposer();
$("message").onkeydown = e => {
  if (e.isComposing || e.keyCode === 229) return;
  if (!$("task-menu").hidden && ["ArrowDown", "ArrowUp", "Escape"].includes(e.key)) {
    e.preventDefault();
    if (e.key === "Escape") return dismissTasks();
    const index = all("#task-list [role=option]").findIndex(item => item.getAttribute("aria-selected") === "true");
    selectTask(index + (e.key === "ArrowDown" ? 1 : -1));
  } else if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
};
$("composer").onsubmit = e => {
  e.preventDefault();
  if (busy || !state.sid) return;
  const value = $("message").value.trim();
  if (commandTasks(value, state.meta) === null) return send(value);
  if ($("task-menu").hidden) return updateComposer();
  $("task-list").querySelector('[aria-selected="true"]')?.click();
};
try {
  const [data] = await Promise.all([api(query("/projects")),health()]);
  projects = data.projects;
  await chooseProject(projects.find(p=>p.project_id===ROAD)?.project_id || projects[0].project_id);
} catch (err) { $("feed").replaceChildren(note(err.message,"error")); }
