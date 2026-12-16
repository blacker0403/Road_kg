// Local state is replaced on project/session changes. Slow responses may only update their own view.
const $ = id => document.getElementById(id);
const all = selector => [...document.querySelectorAll(selector)];
const esc = value => String(value ?? "—").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const enc = encodeURIComponent;
const icon = (id, cls = "") => `<svg class="${cls}" aria-hidden="true"><use href="#icon-${id}"/></svg>`;
const num = (v, d = 0) => v == null || !Number.isFinite(+v) ? "—" : (+v).toLocaleString("zh-CN", {minimumFractionDigits:d, maximumFractionDigits:d});
const pct = n => n == null ? "—" : num(n * 100, 1) + "%";
const wan = n => n == null ? "—" : (+n/10000).toLocaleString("zh-CN", {maximumFractionDigits:6}) + " 万元";
const plus = (n, d = 0) => (n > 0 ? "+" : "") + num(n, d);
const stake = v => v == null ? "未提供桩号" : `K${Math.floor(v/1000)}+${String(+(v%1000).toFixed(3)).replace(/^\d+/, n => n.padStart(3,"0"))}`;
const extent = u => u.start_m == null || u.end_m == null ? u.segment_id : `${stake(u.start_m)} – ${stake(u.end_m)}`;
const ROAD = "road_kg_default";
const tiers = {empty:"空项目", no_fwd:"缺部分弯沉", pci_only:"仅 PCI", no_history:"历史不足", full:"指标齐备"};
const directions = {UP:"上行", DOWN:"下行"};
const structures = {subgrade:"路基", bridge:"桥梁", tunnel:"隧道", culvert:"涵洞"};
const modes = {archived_query:"归档查询", live_inference:"实时推理", live_optimization:"实时优化", counterfactual:"反事实情景"};
const tools = {query_engineering_facts:"工程事实", search_domain_knowledge:"规范检索", run_deontic_screening:"工法筛查",
  optimize_combinatorial_voi:"补测组合", predict_pavement_performance:"实时预测", query_archived_forecast:"归档预测",
  compute_smaa_ranking:"SMAA-2 排序", analyze_treatment_lcca:"寿命周期费用", solve_sectional_portfolio:"连片优化",
  compare_portfolio_plans:"方案对比", inspect_engineering_ledger:"台账查阅"};
const packages = {PKG_FWD:"弯沉与结构强度",PKG_CORING:"取芯与病害深度",PKG_LASER_SURFACE:"路表病害与车辙",PKG_RAP_LAB:"再生旧料试验"};
const reasons = {previous_method_excluded:"原工法受限", no_feasible_contiguous_window:"缺连续施工窗口",
  no_eligible_ordinary_option:"无可用普通工法", outside_segment_scope:"超出单元范围",
  not_selected_under_current_budget_and_constraints:"当前预算和约束下未入选"};
const label = (dict, key) => Object.hasOwn(dict,key) ? dict[key] : key;
const modeBadge = m => m ? `<span class="mode ${esc(m)}" title="${esc(label(modes,m))}">${esc(m)}</span>` : "";
const badges = r => modeBadge(r.execution_mode) +
  (r.source_execution_mode ? ` <span class="tag">${r.cached_reuse?"缓存复用":"已保存方案"} · 原始${esc(label(modes,r.source_execution_mode))}</span>` : "") +
  (r.is_counterfactual && r.execution_mode !== "counterfactual" ? ` <span class="tag counterfactual" title="is_counterfactual = true">反事实</span>` : "");
const note = (s, cls = "notice") => s ? `<p class="${cls}">${esc(s)}</p>` : "";
const metric = (title, val, unit = "", accent = false) => `<div>${esc(title)}<strong class="${accent?"positive":""}">${esc(val)}${unit ? `<small>${esc(unit)}</small>` : ""}</strong></div>`;
const heading = (symbol, title, extra = "") => `<div class="head"><h3>${icon(symbol)}${esc(title)}</h3>${extra}</div>`;
const legend = entries => `<div class="legend">${entries.map(([title,color,shape=""])=>`<span><i class="key ${shape}" style="--color:${color}"></i>${esc(title)}</span>`).join("")}</div>`;
const option = (id, title, chosen) => `<option value="${esc(id)}" ${String(chosen)===String(id)?"selected":""}>${esc(title)}</option>`;
const select = (name, title, entries, chosen) => `<label>${esc(title)}<select id="${name}" name="${name}">${entries.map(([key,text])=>option(key,text,chosen)).join("")}</select></label>`;
const action = (id, title, symbol = "arrow", plan = "") => `<button type="button" class="link" data-action="${id}" data-plan="${esc(plan)}">${esc(title)} ${icon(symbol)}</button>`;
const empty = (title, text, button = "") => `<div class="empty">${icon("stack")}<h3>${esc(title)}</h3><p>${esc(text)}</p>${button}</div>`;
const loading = title => `<div class="loading" role="status">${esc(title)}</div>`;
const details = (caption, value) => `<details><summary>${esc(caption)}</summary><pre>${esc(typeof value==="string" ? value : JSON.stringify(value,null,2))}</pre></details>`;
const table = (headers, rows) => `<div class="scroll" tabindex="0"><table><thead><tr>${headers.map(h=>`<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map(cells=>`<tr>${cells.map(c=>`<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
const path = (base, params = {}) => {
  const q = new URLSearchParams();
  for (const [k,v] of Object.entries(params)) if (v != null && v !== "") q.set(k, v);
  return base + (q.size ? "?" + q.toString() : "");
};
const api = async (url, data) => {
  const init = data instanceof FormData ? {method:"POST",body:data} : data ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)} : {};
  const r = await fetch("/api/v4" + url, init);
  const result = await r.json().catch(()=>null);
  if (!r.ok) {
    const msg = result?.detail;
    throw new Error(Array.isArray(msg) ? msg.map(e=>`${e.loc.at(-1)} · ${e.msg}`).join("，") : msg || `请求失败（${r.status}）`);
  }
  return result;
};
let state = {}, projects = [], llm = {}, toastTimer, busy = false;
let revision = 0;
const projectURL = (suffix, params) => path(`/projects/${enc(state.meta.project_id)}/${suffix}`,params);
const query = (suffix, params) => api(projectURL(suffix,params));
const sessionURL = suffix => `/sessions/${enc(state.sid)}${suffix}`;
const projectName = m => m.project_id === ROAD ? "默认路网" : m.project_id === "empty" ? "空项目" : m.project_id;
const routeName = id => state.meta.project_id === ROAD ? label(state.routeNames,id) : id;
const methodName = id => label(state.catalog,id);
const routeOptions = () => state.meta.route_ids.map(id=>[id,routeName(id)]);
const planOptions = () => [...(state.archive ? [["archived","归档方案"]] : []),
  ...state.plans.map(p=>[p.plan_id,`${p.plan_id} · ${wan(p.budget_yuan)}${p.is_counterfactual?" · 反事实":""}`])];
const peek = sid => `<button class="link" data-unit="${esc(sid)}" title="${esc(sid)}">${esc(shortUnit(sid))}</button>`;
function shortUnit(sid) {
  if (state.meta.project_id !== ROAD) return sid;
  const parts = sid.split("_");
  return `${parts[0]} · ${label(directions,parts.at(-4))} ${parts.at(-3)} · ${stake(+parts.at(-2))}`;
}
function toast(message) {
  clearTimeout(toastTimer);
  $("toast").textContent = message;
  $("toast").hidden = false;
  toastTimer = setTimeout(()=>$("toast").hidden=true,4500);
}
async function health() {
  llm = (await api("/health")).llm;
  $("quota").textContent = `${llm.used} / ${llm.max_calls}`;
  const exhausted = llm.used >= llm.max_calls;
  $("ai-badge").textContent = llm.default_mode==="offline" ? "本地模式" : !llm.ready ? "DeepSeek 未配置" : exhausted ? "AI 额度已用完" : "DeepSeek 已配置";
}
function sidebar(open) {
  $("sidebar").classList.toggle("open",open);
  $("menu-button").setAttribute("aria-expanded",open);
  $("scrim").hidden = !open;
}
function showView(view) {
  $("dialogue").hidden = view !== "dialogue";
  $("science").hidden = view !== "science";
  all("[data-view]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.view === view));
  if (view === "science") $("tab-"+state.tab)?.scrollIntoView({block:"nearest",inline:"nearest"});
}
function tasks() {
  const m = state.meta;
  const general = [["book","空项目专业问答","微表处的适用条件是什么？请查规范依据。"],["route","车辙成因与复核","车辙的成因是什么？如何区分路面和基层变形？"],["stack","数据导入要求","导入检测数据需要哪些字段？"]];
  if (!m.unit_count) return general;
  const road = m.project_id===ROAD;
  const scope = road ? "广云高速" : m.route_ids[0];
  const rows = [["route",road?"广云路况需求分析":"路况需求分析",`请分析${scope}的养护需求并做工法初筛。`],
    ["chart",road?"未来五年衰减预测":"次年路况预测",road?"未来五年衰减最快的路段有哪些？":"预测下一年路面性能，说明外推风险。"]];
  if (m.completeness_tier === "pci_only") return [...rows,["book","缺测时如何初筛","缺少弯沉和钻芯，如何初筛并安排补测？"],general[2]];
  const report = ["book","年度报告与台账","生成年度养护建议报告和六张台账。"];
  if (!road) return [...rows,["stack","候选单元排序","只做本项目的 SMAA 排序。"],report];
  return [...rows,["stack","500 万连片组合","请按500万元预算试排连片投资组合。"],
    ["filter","473 万非网格实算","全网预算473万元，实时求解连片投资组合。"],
    ["split","350 万禁用 HIR 并对比","预算调至350万元，禁用就地热再生，重新试排。","compare"],
    report];
}
function fillSidebar() {
  const m = state.meta;
  $("project-badge").textContent = m.project_id;
  $("tier").textContent = `${tiers[m.completeness_tier]} · ${m.completeness_tier}`;
  $("project").innerHTML = projects.map(p=>option(p.project_id,projectName(p),m.project_id)).join("");
  $("quick-tasks").innerHTML = tasks().map(([symbol,name],i)=>`<button data-task="${i}">${icon(symbol)}${esc(name)}</button>`).join("");
  $("profile").innerHTML = `<div class="caption">${icon("database")}项目概况</div>` + (m.unit_count ?
    [["路线",`${m.route_ids.length} 条`],["登记单元",`${num(m.unit_count)} 个`],["检测年份",m.years.length===1?m.years[0]:`${m.years[0]} – ${m.years.at(-1)}`]].map(([k,v])=>`<div class="row">${k}<b>${esc(v)}</b></div>`).join("") : "仅使用通用规范与工法知识。");
}
function welcome() {
  const m = state.meta;
  const starters = !m.unit_count || m.completeness_tier==="pci_only" ? [0,1,2] : [0,1,3];
  return `<div class="welcome">${$("landscape").innerHTML}<h2>${m.unit_count?"从哪段路开始分析？":"今天想讨论哪类养护问题？"}</h2>
    <p>${m.unit_count ? `已接入 ${m.route_ids.length} 条路线、${num(m.unit_count)} 个登记单元，可从路况、预测或方案入手。`:"可以直接查阅规范、讨论工法，或导入本地检测表。"}</p>
    <div class="starters">${starters.map(i=>`<button data-task="${i}">${icon(tasks()[i][0])}${esc(tasks()[i][2])}${icon("arrow")}</button>`).join("")}</div></div>`;
}
function constraints() {
  const c = state.constraints || {};
  const entries = [];
  if (state.meta.unit_count) {
    entries.push(["route",c.route_ids?.length ? c.route_ids.map(routeName).join("、") : "全网"]);
    if (c.segment_ids?.length) entries.push(["pin",`${c.segment_ids.length} 个单元`]);
    entries.push(["filter",c.budget_yuan ? wan(c.budget_yuan) : "预算未设"]);
    if (c.allowed_treatments != null) entries.push(["filter","仅允许 "+(c.allowed_treatments.map(methodName).join("、") || "无工法")]);
    if (c.excluded_treatments?.length) entries.push(["filter","禁用 "+c.excluded_treatments.map(methodName).join("、")]);
    if (state.latest) entries.push(["stack",state.latest]);
  } else entries.push(["book","仅通用知识"]);
  $("constraints").innerHTML = entries.map(([i,v])=>`<span>${icon(i)}${esc(v)}</span>`).join("");
}
function updateControls() {
  for (const id of ["sessions","new-session","project","import-button"]) $(id).disabled = busy;
  document.querySelector('[data-view="science"]').disabled = !state.sid || busy && $("science").hidden;
  $("send").disabled = busy || !state.sid || !$("message").value.trim();
  all("[data-task],#solve button[type=submit]").forEach(b=>b.disabled=busy);
}
async function loadPlans(s = state) {
  const data = await query("plans");
  s.archive = data.archived_available;
  s.plans = data.plans;
  s.catalog = data.treatments;
  s.priced = data.priced_treatments;
  s.routeNames = data.route_names || {};
  if (!s.plan || !s.plans.some(p=>p.plan_id === s.plan) && s.plan!=="archived") s.plan = data.latest_plan_id || (s.archive ? "archived" : null);
}
async function chooseProject(id, fresh = false, sid = null) {
  sidebar(false);
  showView("dialogue");
  const meta = projects.find(p=>p.project_id===id);
  const s = state = {meta, tab:"forecast", route:meta.route_ids[0], plans:[], turns:[], catalog:{}, routeNames:{},
    constraints:{}, inspectSeq:0, ledgerSeq:0, plotSeq:0, rankSeq:0};
  ++revision;
  busy = true;
  updateControls();
  $("feed").innerHTML = loading("正在打开项目…");
  $("bench").replaceChildren();
  $("constraints").replaceChildren();
  $("message").value = "";
  $("message").style.height = "";
  $("sessions").replaceChildren();
  fillSidebar();
  try {
    let [{sessions}] = await Promise.all([api(path("/sessions",{project_id:id})),loadPlans(s)]);
    if (state !== s) return;
    if (fresh || !sessions.length) {
      const session = await api("/sessions",{project_id:id});
      sessions.unshift(session);
    }
    s.sid = sid || sessions[0].session_id;
    const history = await api(sessionURL(""));
    if (state !== s) return;
    s.turns = history.turns;
    s.constraints = history.constraints;
    s.latest = history.latest_plan_id;
    s.plan = s.latest || (s.archive ? "archived" : s.plan);
    s.route = s.constraints.route_ids[0] || (id===ROAD && meta.route_ids.find(r=>r.startsWith("G80_"))) || meta.route_ids[0];
    s.segment = s.constraints.segment_ids[0];
    const last = s.turns.at(-1);
    if (last && last.latest_plan_id===s.latest) syncContext(last);
    s.tab = (last?.latest_plan_id===s.latest && last?.active_tab_hint) || (s.latest ? "optimization" : "forecast");
    $("sessions").innerHTML = sessions.map((row,i)=>{
      const stamp = row.created_at ? new Date(row.created_at).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}) : "刚刚创建";
      return option(row.session_id,`会话 ${sessions.length-i} · ${stamp}`,s.sid);
    }).join("");
    renderFeed();
    constraints();
  } catch(e) {
    $("feed").innerHTML = note(e.message,"error");
  } finally {
    busy = false;
    updateControls();
  }
}

function rich(text, turn) {
  // Only the two bits of formatting emitted by Wave 2 are interpreted.
  return esc(text).replace(/\*\*([^*\n]+)\*\*/g,"<strong>$1</strong>")
    .replace(/\[(E\d+)\]/g,(match,id)=>turn.execution_modes[id] ? `<button class="evidence" data-turn="${turn.turn_idx}" data-ref="${id}">${match}</button>` : match)
    .replace(/\b(archived_query|live_inference|live_optimization|counterfactual)\b/g,modeBadge);
}
function renderTurn(t) {
  const v = t.verification;
  const prose = t.answer.split(/\n\n+/).map(p=>`<p class="${p.startsWith("参考单价")?"note":""}">${rich(p,t)}</p>`).join("");
  const trace = t.receipts.map(r=>`<div class="receipt"><button class="evidence" data-turn="${t.turn_idx}" data-ref="${esc(r.receipt_id)}">[${esc(r.receipt_id)}]</button>
    ${esc(label(tools,r.tool_name))}${badges(r)}<small>${num(r.elapsed_ms)} ms</small></div><p>${esc(r.summary)}</p>`).join("");
  const decision = !v.ok ? "回执核验未通过" : t.receipts.length ? "回执核验通过" : "无工程回执";
  const model = t.llm_usage.at(-1)?.model;
  const source = t.intent==="identity" ? "本地配置" : t.llm_mode==="live" ? model || "AI 回答" :
    t.llm_usage.length ? `${model || "AI"} · 已回退到本地回答` : "本地回答";
  const warning = t.diagnostics.includes("unknown_receipt") ? "模型草稿引用了本轮不存在的证据，已改用本地回答。" : "";
  const traceTitle = t.tool_calls.length ? `${decision} · ${t.tool_calls.length} 次工具调用 · 执行过程` : "回答来源";
  const show = t.delivery ? action("ledgers","预览报告与台账","book",t.delivery.plan_id) :
    t.plan_events.length ? action("optimization","查看施工段与预算","arrow",t.latest_plan_id) :
    t.receipts.length && t===state.turns.at(-1) ? action(t.active_tab_hint,"在工作台查看详情") : "";
  return `<div class="user">${esc(t.message)}</div>
    <article class="answer">
      <div class="byline"><span class="avatar">${icon("road")}</span>养护智能体 <small>${esc(source)} · ${num(t.latency_ms/1000,1)} 秒</small></div>
      ${note(warning,"diagnostic")}
      <div class="prose">${prose}</div>
      ${t.tool_calls.length || t.llm_usage.length || t.diagnostics.length || !v.ok ? `
      <details class="timeline"><summary>${v.ok && t.receipts.length ? icon("check") : ""} ${traceTitle}</summary>
        <div class="trace"><code>plan_turn</code> · ${esc(t.intent)} · ${t.tool_rounds} 轮
          <p><code>tool_calls</code></p>${trace || (t.tool_calls.length?"本轮未获得有效工具回执。":"本轮未调用工程工具。")}
          ${t.tool_calls.length!==t.receipts.length ? details("查看全部调用参数",t.tool_calls):""}
          ${t.reused.length ? `<p>复用 ${esc(t.reused.join("、"))}</p>`:""}
          ${t.invalidated.length ? `<p>失效 ${esc(t.invalidated.join("、"))}</p>`:""}
          <p><code>verification</code> · ${decision}</p>
          ${[...v.warnings,...v.errors,...t.diagnostics].map(s=>note(s,"fine")).join("")}
          ${t.llm_usage.length ? `<p>本轮 DeepSeek 调用 ${t.llm_usage.length} 次</p>`:""}
        </div>
      </details>` : ""}${show}
    </article>`;
}
function renderFeed() {
  $("feed").innerHTML = state.turns.length ? state.turns.map(renderTurn).join("") : welcome();
  $("feed").scrollTop = $("feed").scrollHeight;
}
function syncContext(t) {
  if (state.constraints.route_ids.length===1 && state.constraints.route_ids[0]!==state.route) {
    setRoute(state.constraints.route_ids[0]);
  }
  if (state.constraints.segment_ids.length===1) focusUnit(state.constraints.segment_ids[0]);
  const loc = t.receipts.flatMap(r=>r.result.rapid_decay || [])[0];
  if (loc && t.active_tab_hint==="forecast") focusUnit(loc.segment_id,loc.route_id);
  const screening = t.receipts.find(r=>r.tool_name==="run_deontic_screening");
  if (screening && t.active_tab_hint==="knowledge") {
    const claim = t.claims.find(c=>c.receipt_id===screening.receipt_id && c.result_path.startsWith("decisions."));
    const row = screening.result.decisions[claim?.result_path.split(".")[1]];
    if (row) focusUnit(row.segment_id,row.route_id);
  }
  const ledger = t.receipts.find(r=>r.tool_name==="inspect_engineering_ledger");
  if (ledger || t.delivery) {
    selectedPlan(ledger?.result.plan_id || t.delivery.plan_id);
    state.ledger = ledger?.result.ledger.slice(0,2) || "01";
  }
  const tests = t.receipts.find(r=>r.tool_name==="optimize_combinatorial_voi");
  if (tests) {
    state.voi={...tests.result,execution_mode:tests.execution_mode,is_counterfactual:tests.is_counterfactual};
    state.voiBudget=tests.params.budget_yuan/10000;
    state.voiRoute=tests.params.route_ids?.length===1 ? tests.params.route_ids[0] : "";
    state.voiScope=tests.params;
  }
  const ranking = t.receipts.find(r=>r.tool_name==="compute_smaa_ranking");
  if (ranking) {
    state.rankRoute=ranking.params.route_ids?.length===1 ? ranking.params.route_ids[0] : "";
    state.weight=ranking.params.weight_regime;
    state.topK=ranking.params.top_k;
  }
  const comparison = t.receipts.find(r=>r.tool_name==="compare_portfolio_plans");
  if (comparison) state.compare = [comparison.result.plan_a,comparison.result.plan_b];
  const v32Receipt = t.receipts.find(r=>r.result?.v3_2_preview);
  if (v32Receipt) {
    const p = v32Receipt.result.v3_2_preview;
    state.v32Scenario = p.scenario || "medium";
    if (p.intervention) {
      state.v32Treatment = p.intervention.treatment_id || "";
      state.v32Year = String(p.intervention.treatment_year || "2027");
      state.v32Timing = p.intervention.requested_timing || "pre_inspection";
    } else if (v32Receipt.tool_name === "query_archived_forecast") {
      state.v32Treatment = "";
    }
    if (p.segment_id) focusUnit(p.segment_id, p.route_id);
  }
}
async function send(message, compare = false) {
  if (busy || !message.trim() || !state.sid) return;
  busy = true;
  showView("dialogue");
  updateControls();
  sidebar(false);
  const previous = state.latest || state.plan;
  $("message").value = "";
  $("message").style.height = "";
  $("feed").querySelector(".welcome")?.remove();
  $("feed").insertAdjacentHTML("beforeend",`<div class="user">${esc(message)}</div><div class="waiting">正在准备回答…</div>`);
  $("feed").scrollTop = $("feed").scrollHeight;
  try {
    const t = await api(sessionURL("/chat"),{message});
    state.turns.push(t);
    state.constraints = t.constraints;
    state.latest = t.latest_plan_id;
    if (t.plan_events.length) {
      selectedPlan(state.latest);
      state.solveDraft = null;
      state.solveMessage = "";
      state.compare = null;
      await loadPlans();
    }
    if (t.receipts.length || t.delivery) syncContext(t);
    if (compare && previous && t.plan_events.length) state.compare = [previous,state.latest];
    renderFeed();
    constraints();
    if (t.receipts.length || t.delivery) {
      ++revision;
      state.tab = compare && previous && t.plan_events.length ? "compare" : t.active_tab_hint;
      $("bench").replaceChildren();
    }
    if (compare && !previous && t.plan_events.length) toast("已保存首个方案。生成第二个方案后即可对比。");
    if (t.llm_mode !== "live" && t.diagnostics.length && !t.diagnostics.includes("unknown_receipt")) toast(t.diagnostics[0]);
  } catch(e) {
    renderFeed();
    $("message").value = message;
    toast(e.message);
  } finally {
    busy = false;
    updateControls();
    health().catch(e=>toast(e.message));
  }
}
function drawer(title, body) {
  $("drawer-title").textContent = title;
  $("drawer-body").innerHTML = body;
  if (!$("drawer").open) $("drawer").showModal();
  $("drawer").scrollTop = 0;
}
function evidence(idx, id) {
  const t = state.turns.find(t=>t.turn_idx===idx);
  const r = t?.receipts.find(r=>r.receipt_id===id);
  if (!r) return;
  const d = r.result;
  const cards = (d.cards || []).map(c=>`<article><h4>${esc(c.standard || c.kind)} ${esc(c.clause_number || "")}</h4>
    <p>${esc(c.text)}</p><small>${c.anchor_verified?"已核对原文":"知识条目"} · ${esc(c.review_status || c.kind)}</small>
    <p class="fine">${esc(c.source_locator || c.id)}</p></article>`).join("");
  const rows = [d.units,d.decisions,d.rapid_decay,d.annual,d.forecasts,d.rankings,d.options,d.workorders,d.rows]
    .filter(Array.isArray).flat();
  const ids = [...new Set(rows.map(row=>row.segment_id).filter(Boolean))].slice(0,12);
  drawer(`[${id}] ${label(tools,r.tool_name)}`,`<div class="tagline">${badges(r)}<span class="subtle">${esc(r.data_source)}</span></div>
    <section><h3>${esc(r.summary)}</h3><p class="fine">${esc(r.unit_and_scope)}</p></section>${cards}
    ${ids.length?`<section><h3>关联单元</h3><div class="flex">${ids.map(peek).join("")}</div></section>`:""}
    ${d.plan_id?`<section><h3>${esc(d.plan_id)}</h3>${action("ledgers","查阅方案台账","book",d.plan_id)}</section>`:""}
    <section><h3>证据与复核</h3><p class="fine">${esc(r.input_data_version)}</p>
    ${details(`来源索引 · ${r.evidence_refs.length} 项`,r.evidence_refs)}${details("工具参数",r.params)}
    ${details("完整结构化回执",r)}</section>`);
}
function setRoute(id) {
  Object.assign(state,{route:id,direction:null,lane:null,segment:null,unit:null,strip:null,voi:null});
}
function focusUnit(sid, routeId) {
  const route = routeId || (state.meta.project_id===ROAD ? state.meta.route_ids.find(r=>sid.startsWith(r+"_")) : null);
  if (route && route!==state.route) setRoute(route);
  state.segment = sid;
  state.unit = null;
}
async function inspect(sid) {
  const s = state;
  drawer("单元详情",loading("正在关联事实、规范、预测与方案…"));
  const render = ++s.inspectSeq;
  try {
    const u = s.unit?.segment_id===sid ? s.unit : await query("unit/"+enc(sid),{plan_id:s.plan});
    if (s!==state || s.inspectSeq!==render || !$("drawer").open) return;
    const f = u.facts, a = u.forecast.annual[0], r = u.smaa.rankings[0], p = u.portfolio.assignment;
    const factRows = Object.entries({historical_metrics:"历年检测",distress_items:"病害明细",structures:"结构",traffic:"交通",maintenance_records:"养护标注",conflicts:"冲突记录"})
      .map(([key,name])=>details(`${name} · ${f[key].length} 条`,f[key])).join("");
    drawer("单元详情",`<b>${esc(sid)}</b><div class="tagline">${esc(routeName(f.units[0].route_id))} ${action("locate","定位到路段图","pin")}</div>
      <section>${heading("database","工程事实",badges(f))}<p>历史记录按原始空间粒度展示。空白养护记录保留为未知。</p>${details("单元与来源",f.units)}${factRows}</section>
      <section>${heading("book","规范适用性",badges(u.rules))}${matrix(u.rules)}</section>
      <section>${heading("chart","年度与五年预测",badges(u.forecast))}${a?forecastBody(u.forecast):note(u.forecast.notice)}</section>
      <section>${heading("stack","SMAA-2 优先排序",badges(u.smaa))}${r?`<p>全网期望名次 ${num(r.expected_rank,2)}，期望 MRI ${num(r.expected_mri,2)}，进入前 ${u.smaa.top_k} 名概率 ${pct(r.p_top_k)}。</p>`:note(u.smaa.notice || "该单元未进入当前项目的排序候选池。")}</section>
      <section>${heading("route","连片方案",badges(u.portfolio))}<p>${esc(p ? `${u.portfolio.plan_id} · ${p.section_id} · ${p.station_range} · ${p.treatment_name}` : u.portfolio.plan_id ? `${u.portfolio.plan_id} · 未入选` : "本项目尚未求解。")}</p></section>
      <section>${heading("filter","补测建议",badges(u.voi))}<p>${esc(u.voi.suggested_packages.map(k=>label(packages,k)).join("、") || "未匹配到补测包。")}</p>
      ${details("待核字段",u.voi.missing_fields)}${details(`当前方案工单 · ${u.voi.workorders.length} 条`,u.voi.workorders)}</section>`);
    $("drawer-body").querySelector('[data-action="locate"]').onclick = ()=>{
      $("drawer").close();
      setRoute(f.units[0].route_id);
      state.segment=sid;
      openTab("forecast",true);
    };
  } catch(e) { if (s===state && s.inspectSeq===render) $("drawer-body").innerHTML = note(e.message,"error"); }
}

const TEAL = "#08785f", BLUE = "#347d9c", ORANGE = "#c46b23";
const chart = (h, title, body) => `<svg class="chart" viewBox="0 0 500 ${h}" role="img" aria-label="${esc(title)}">${body}</svg>`;
const line = (x1,y1,x2,y2,stroke="#ceded7",attrs="") => `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${stroke}" ${attrs}/>`;
const txt = (x,y,t,anchor="middle",cls="") => `<text x="${x}" y="${y}" text-anchor="${anchor}" class="${cls}">${esc(t)}</text>`;
const dot = (x,y,color,r=3,tip="") => `<circle cx="${x}" cy="${y}" r="${r}" stroke="white" stroke-width="1.4" fill="${color}"><title>${esc(tip)}</title></circle>`;
const polyline = (coords,color) => `<polyline points="${coords.join(" ")}" fill="none" stroke="${color}" stroke-linejoin="round" stroke-width="2.25"/>`;
const scale = (min,max,lo,hi) => x => lo + (hi-lo) * (x-min) / (max-min || 1);
const horizontal = (y, value, x=32, end=470) => line(x,y,end,y,"#e1ebe6",'class="gridline"') + txt(x-6,y+4,value,"end");
function stripChart(units, active) {
  const geometry = units.every(u=>u.start_m!=null && u.end_m!=null);
  const lo = geometry ? units[0].start_m : 0, hi = geometry ? Math.max(...units.map(u=>u.end_m)) : units.length;
  const x = scale(lo,hi,32,488);
  const bottom = Math.max(0,Math.min(80, Math.floor(Math.min(...units.map(u=>u.pci_standard_t))/10)*10));
  const y = scale(bottom,100,83,13);
  let bars = "", overlay = "", highlight = "";
  units.forEach((u,i)=>{
    const x1 = x(geometry?u.start_m:i), x2 = x(geometry?u.end_m:i+1), w = x2-x1;
    const center = (x1+x2)/2, score = u.pci_standard_t;
    const color = score<90 ? "#de9851" : score<95 ? "#69b49c" : "#188269";
    const rect = (top,h,fill) => `<rect x="${x1}" width="${Math.max(.2,w-.15)}" y="${top}" height="${h}" fill="${fill}"/>`;
    bars += rect(y(score),Math.max(1,83-y(score)),color);
    bars += rect(88,7,["bridge","tunnel"].includes(u.structure_category) ? BLUE : "#d3e2da");
    if (u.treatment_id) bars += rect(99,4,"#8552a1");
    if (u.safety_recheck) bars += `<path d="M${center} 2l-3 6h6z" fill="#b54527"/>`;
    if (i===active) highlight = line(center,9,center,105,"#163d35",'stroke-width="1.6"')+dot(center,y(score),"#163d35",4);
    overlay += `<rect data-index="${i}" x="${x1}" y="0" width="${w}" height="106" fill="transparent"/>`;
  });
  const count = geometry ? 5 : Math.min(5,units.length);
  const ticks = Array.from({length:count},(_,i)=>{
    const v = geometry ? lo+(hi-lo)*i/4 : Math.round((hi-1)*i/(count-1 || 1))+.5;
    return txt(x(v),121,geometry?stake(Math.round(v)):`#${Math.ceil(v)}`,count===1?"middle":i===0?"start":i===count-1?"end":"middle");
  }).join("");
  return chart(128,"线性路段图。左右方向键切换单元，回车查看详情。",[bottom,(100+bottom)/2,100].map(v=>horizontal(y(v),v,32,488)).join("") + bars+ticks+highlight+overlay);
}
function quantileChart(a) {
  const lo = Math.min(a.pci_standard_conformal_lo,a.pci_standard_q05), hi = Math.max(a.pci_standard_conformal_hi,a.pci_standard_q95);
  const x = scale(Math.max(0,Math.floor(lo-1)),Math.min(100,Math.ceil(hi+1)),15,485);
  const q = k=>x(a[`pci_standard_q${k}`]);
  return chart(62,"PCI 预测分布，显示 10%、25%、50%、75%、90% 分位点",
    line(15,28,485,28,"#deebe5",'stroke-width="6" stroke-linecap="round"') +
    line(q("10"),28,q("90"),28,TEAL,'stroke-width="2"') +
    ["10","90"].map(k=>line(q(k),21,q(k),35,TEAL,'stroke-width="2"')).join("") +
    `<rect x="${q("25")}" y="19" width="${Math.max(.8,q("75")-q("25"))}" height="18" rx="4" fill="#97d3be"/>` +
    line(q("50"),15,q("50"),40,"#075c4d",'stroke-width="3"') +
    txt(Math.max(48,Math.min(452,q("50"))),10,`P50  ${num(a.pci_standard_q50,2)}`,"middle","focus") +
    txt(15,55,`P10  ${num(a.pci_standard_q10,2)}`,"start") + txt(485,55,`P90  ${num(a.pci_standard_q90,2)}`,"end"));
}
function scenarioChart(env) {
  const values = env.flatMap(e=>[e.pci_min,e.pci_max]);
  const low = Math.floor(Math.min(...values)-.5), high = Math.min(100,Math.ceil(Math.max(...values)+.5));
  const x = scale(0,env.length-1,62,432), y = scale(low,high,125,21), risk = scale(0,1,125,21);
  const coords = (key,fy)=>env.map((e,i)=>`${x(i)},${fy(e[key])}`);
  const band = [...coords("pci_min",y),...coords("pci_max",y).reverse()];
  const axis = [0,.5,1].map(t=>horizontal(risk(t),num(low+t*(high-low),1),38,456)+txt(463,risk(t)+4,`${t*100}%`,"start")).join("");
  return chart(152,"五年规划情景，左轴为 PCI 期望值，右轴为各年预警概率",axis+
    `<polygon points="${band.join(" ")}" fill="#c2e7d9" opacity=".8"/>`+
    polyline(coords("pci_stabilized_ipcw",y),TEAL)+polyline(coords("risk_stabilized_ipcw",risk),ORANGE)+
    env.map((e,i)=>dot(x(i),y(e.pci_stabilized_ipcw),TEAL,4,`${e.target_year} · PCI 期望值 ${num(e.pci_stabilized_ipcw,2)}`)+
      txt(x(i),y(e.pci_stabilized_ipcw)-9,num(e.pci_stabilized_ipcw,2),"middle","focus")+
      dot(x(i),risk(e.risk_stabilized_ipcw),ORANGE,3.8,`预警 ${pct(e.risk_stabilized_ipcw)}`)+txt(x(i),146,e.target_year)).join(""));
}
function planningScenario(a, env) {
  const first = env.find(e=>e.target_year===a.target_year);
  const comparison = first ? `同为 ${a.target_year} 年，年度模型的中位数是 ${num(a.pci_standard_q50,2)}，这里的期望值是 ${num(first.pci_stabilized_ipcw,2)}。两者独立计算。` : "";
  const scores = env.map(e=>Math.round(e.pci_stabilized_ipcw*100));
  const rising = scores.some((v,i)=>i>0 && v>scores[i-1]);
  const above = first && Math.round(first.pci_stabilized_ipcw*100)>Math.round(a.pci_standard_t*100);
  return `<section><h4>五年规划情景 · 马尔可夫模型</h4>
    ${legend([["PCI 期望值",TEAL,"rule"],["敏感性范围","#b6dfd1"],["年度预警概率",ORANGE,"rule"]])}
    ${scenarioChart(env)}
    <p class="caption-line">交通量年增长 ${pct(env[0].traffic_growth)}。左轴为 PCI，右轴为当年 PCI 低于 ${num(a.tau_crit,1)} 的概率。</p>
    <p class="scenario-note">${esc(comparison)}${rising || above ?
      (rising ? "曲线出现回升。" : "规划首年的期望值高于基年实测值。") +
      "模型允许路况从较差等级转向较好等级，不能据此认定路面自行恢复或养护已见效。" :
      "模型根据各路况等级的转移概率估计未来分布，供路网规划参考。"}</p>
    <details><summary>逐年数据与预测口径</summary>${table(["年份","PCI 期望值","敏感性范围","预警概率"],env.map(e=>[e.target_year,num(e.pci_stabilized_ipcw,2),`${num(e.pci_min,2)} – ${num(e.pci_max,2)}`,pct(e.risk_stabilized_ipcw)]))}
    <p class="fine">从 ${a.as_of_year} 年实测 PCI 所在等级起算，按各等级的概率加权求平均。阴影表示不同删失处理方法下的估计范围，不代表预测区间。计算未计入所选方案的处治效果。</p></details></section>`;
}
function forecastBody(data, unit) {
  const a = data.annual[0], env = data.envelope;
  if (!a) return note(data.notice || "暂无该单元的预测。");
  const warning = a.input_mode==="pci_fallback" ? "辅助指标不全，仅预测 PCI，PQI 留空。" : "";
  const change = Math.round((a.pci_standard_q50-a.pci_standard_t)*100)/100;
  const trend = change ? `${change>0?"上升":"下降"} ${num(Math.abs(change),2)} 分` : "持平";
  const scores = ["pci_standard","rqi","rdi","pbi","sri","pqi"];
  const measured = unit ? `<details><summary>实测指标与次年预测</summary>${table(["指标",`${a.as_of_year} 实测`,`${a.target_year} 中位数`],
    scores.map(k=>[k==="pci_standard"?"标准 PCI":k.toUpperCase(),num(unit[k+"_t"],2),
      num(k==="pqi"?a.pqi:a[k+"_q50"],2)]))}<p class="fine">破折号表示该项缺测或未预测。</p></details>`:"";
  return `<div class="forecast-models"><section><h4>次年预测 · 年度模型</h4>
    <div class="metrics">${metric(`${a.as_of_year} 实测 PCI`,num(a.pci_standard_t,2))}
    ${metric(`${a.target_year} 中位数`,num(a.pci_standard_q50,2),"",true)}
    ${metric("共形区间",`${num(a.pci_standard_conformal_lo,1)} – ${num(a.pci_standard_conformal_hi,1)}`)}
    ${metric(`低于 ${num(a.tau_crit,1)} 的概率`,pct(a.pci_standard_prob_lt_threshold_cdf))}</div>
    ${quantileChart(a)}
    <p class="caption-line">预测中位数较 ${a.as_of_year} 年实测值${trend}。年度模型训练截至 ${a.trained_through} 年。</p>
    ${warning?note(warning,"caption-line"):""}${measured}
    ${a.ood_warning_level && a.ood_warning_level!=="NORMAL" ? note(`外推提示 · ${a.ood_warning_level}，请结合本地检测复核。`,"diagnostic"):""}
    ${env.length ? "" : note(data.notice,"caption-line")}</section>
    ${env.length ? planningScenario(a,env) : ""}</div>`;
}
const v32Scenarios = [["baseline","基准增长 (0%)"],["low","低增长 (0%)"],["medium","中增长 (3%)"],["high","高增长 (5%)"]];
const v32Timings = [["pre_inspection","当年检测前施工（当年体现）"],["post_inspection","当年检测后施工（次年体现）"]];
function v32ScenarioChart(v32, showObs = true) {
  const nat = v32.natural_path || [];
  if (!nat.length) return "";
  const iv = v32.intervention;
  const hasApplied = Boolean(iv && iv.applied_rho != null && iv.selected_path?.length);
  const alt = hasApplied ? iv.selected_path : [];
  const allVals = [v32.y0, v32.x0_q05, v32.x0_q95, ...nat.flatMap(r=>[r.x_q05, r.x_q95, ...(showObs ? [r.y_q05, r.y_q95] : [])]),
    ...alt.flatMap(r=>[r.x_q05, r.x_q95, ...(showObs ? [r.y_q05, r.y_q95] : [])])].filter(v=>v!=null && Number.isFinite(+v));
  const low = Math.max(0, Math.floor(Math.min(...allVals) - 1));
  const high = Math.min(100, Math.ceil(Math.max(...allVals) + 1));
  const years = [v32.as_of_year, ...nat.map(r=>r.target_year)];
  const x = scale(0, years.length - 1, 56, 488), y = scale(low, high, 142, 20);
  const axis = [0, .5, 1].map(t=>horizontal(y(low + t*(high-low)), num(low + t*(high-low), 1), 46, 492)).join("");
  const obsBand = showObs ? `<polygon points="${[...nat.map((r,i)=>`${x(i+1)},${y(r.y_q05)}`), ...nat.map((r,i)=>`${x(i+1)},${y(r.y_q95)}`).reverse()].join(" ")}" fill="#cfe2ef" opacity=".48"/>` : "";
  const altObsBand = (showObs && hasApplied) ? `<polygon points="${[...alt.map((r,i)=>`${x(i+1)},${y(r.y_q05)}`), ...alt.map((r,i)=>`${x(i+1)},${y(r.y_q95)}`).reverse()].join(" ")}" fill="#f6cfa6" opacity=".42"/>` : "";
  const natBand = `<polygon points="${[`${x(0)},${y(v32.x0_q05)}`, ...nat.map((r,i)=>`${x(i+1)},${y(r.x_q05)}`), ...nat.map((r,i)=>`${x(i+1)},${y(r.x_q95)}`).reverse(), `${x(0)},${y(v32.x0_q95)}`].join(" ")}" fill="#bfe4d7" opacity=".68"/>`;
  const natLine = polyline([`${x(0)},${y(v32.x0_mean)}`, ...nat.map((r,i)=>`${x(i+1)},${y(r.x_mean)}`)], TEAL);
  const altLine = hasApplied ? `<polyline points="${[`${x(0)},${y(v32.x0_mean)}`, ...alt.map((r,i)=>`${x(i+1)},${y(r.x_mean)}`)].join(" ")}" fill="none" stroke="${ORANGE}" stroke-width="2.4" stroke-dasharray="6 4" stroke-linejoin="round"/>` : "";
  const dots = [
    dot(x(0), y(v32.y0), "#1f2937", 4, `${v32.as_of_year} 实测 PCI ${num(v32.y0,2)}`) +
    dot(x(0), y(v32.x0_mean), TEAL, 4, `${v32.as_of_year} 潜在初值 ${num(v32.x0_mean,2)}`) +
    txt(x(0), 160, v32.as_of_year),
    ...nat.map((r,i)=>dot(x(i+1), y(r.x_mean), TEAL, 3.8, `${r.target_year} 无养护潜态 ${num(r.x_mean,2)}`) +
      txt(x(i+1), y(r.x_mean) - 9, num(r.x_mean,2), "middle", "focus") +
      (hasApplied ? dot(x(i+1), y(alt[i].x_mean), ORANGE, 3.6, `${r.target_year} 指定养护潜态 ${num(alt[i].x_mean,2)}`) : "") +
      txt(x(i+1), 160, r.target_year))
  ].join("");
  const title = hasApplied ? "prediction_v3_2 无养护 vs 指定养护潜态与各自预计检测范围 (P05–P95)" : "prediction_v3_2 潜在 PCI 与预计检测范围 (P05–P95)";
  return chart(170, title, axis + obsBand + altObsBand + natBand + natLine + altLine + dots);
}
function forecastV32Panel(v32, unit, s = state) {
  if (!v32) return "";
  if (v32.status === "unavailable") return note(v32.notice || "暂无 prediction_v3_2 隔离预览数据。");
  const nat = v32.natural_path || [], end = nat.at(-1) || {};
  const iv = v32.intervention, showObs = s.v32ShowObs !== false;
  const hasApplied = Boolean(iv && iv.applied_rho != null && iv.selected_path?.length);
  const catalog = v32.treatment_catalog || [];
  const treatmentOpts = [["", "不安排养护（纯自然衰减）"], ...catalog.map(c=>[c.treatment_id, `${c.name}（${c.n_projects} 工程${c.evidence_tier==="insufficient_empirical_evidence"?" · 证据不足":""}）`])];
  const years = nat.map(r=>[String(r.target_year), `${r.target_year} 年`]);
  const tierLabel = iv ? (iv.evidence_tier==="clustered_observational" ? `有严格实证 (${iv.n_projects} 工程 / ${iv.n_units} 单元)` : `证据不足 (${iv.n_projects} 严格工程 / ${iv.mixed_projects} 混合回填)`) : "未指定施工（纯自然衰减）";
  const routeNote = iv?.routes ? `；严格样本来源路线：${esc(iv.routes)}（跨路线迁移需结合本地结构核验）` : "";
  const supportWarn = (hasApplied && !iv.in_support && iv.pci_min != null && iv.pci_max != null) ?
    note(`外推提示：当前施工前预估 PCI 位于严格支持域 [${num(iv.pci_min,2)}, ${num(iv.pci_max,2)}] 之外。`, "diagnostic") : "";
  const ivNotice = !iv ? "" : iv.applied_rho == null ?
    note(`指定 ${iv.treatment_year} 年实施 ${iv.treatment_name}：本地严格跨年工程数 ${iv.n_projects} 项（混合回填 ${iv.mixed_projects} 项），证据不足（insufficient_empirical_evidence），不虚构恢复点值。检测前与检测后两套时序均保留自然衰减曲线。`, "diagnostic") :
    note(`指定 ${iv.treatment_year} 年实施 ${iv.treatment_name}（${iv.requested_timing==="post_inspection"?"检测后":"检测前"}施工，有效年 ${iv.effective_year}）：参考恢复率 ρ = ${num(iv.applied_rho,3)}（条件关联，非因果效应），施工前轨迹与无养护完全一致${routeNote}。`, "scenario-note");
  const rows = nat.map((r,i)=>{
    const alt = iv?.selected_path?.[i];
    const altCell = !iv ? "未指定" : iv.applied_rho == null ? `${num(r.x_mean,2)}（回退自然）` : `${num(alt.x_mean,2)} (${plus(alt.x_difference,2)})`;
    const obsRow = hasApplied ? alt : r;
    return [r.target_year, `${num(r.x_mean,2)} (${num(r.x_q05,1)}–${num(r.x_q95,1)})`, altCell,
      `${num(obsRow.y_mean,2)} (${num(obsRow.y_q05,1)}–${num(obsRow.y_q95,1)})`, pct(r.x_risk), pct(obsRow.y_risk)];
  });
  const evRows = (v32.evidence || []).map(e=>[
    `${e.as_of_year}→${e.after_eval_year}`,
    `${num(e.pci_standard_t,2)} → ${num(e.target_pci_standard_t1,2)} (${plus(e.target_delta_pci_standard,2)})`,
    esc(e.evidence_label || e.evidence_class),
    esc(e.event_ids || (e.suspected_routine_patch ? "修补变化线索" : "—")),
    e.neighbor_n ? `${e.neighbor_rises}/${e.neighbor_n}` : "—",
  ]);
  return `<div class="v32-card">
    <div class="minor-title"><span>潜在状态与情景对照 · <code>prediction_v3_2</code>（口径：标准 PCI${v32.input_mode==="pci_fallback"?" · pci_fallback PQI 留空":""}）</span>
      <span class="tag ${iv?.applied_rho==null && iv ? "warn":""}">${esc(tierLabel)}</span></div>
    <div class="v32-controls">
      ${select("v32-scenario", "交通情景", v32Scenarios, s.v32Scenario || v32.scenario || "medium")}
      ${select("v32-treatment", "指定养护工法", treatmentOpts, s.v32Treatment || "")}
      <label>施工年份<select id="v32-year" ${!(s.v32Treatment)?"disabled":""}>${years.map(([k,t])=>option(k,t,s.v32Year||"2027")).join("")}</select></label>
      <label>施工时序<select id="v32-timing" ${!(s.v32Treatment)?"disabled":""}>${v32Timings.map(([k,t])=>option(k,t,s.v32Timing||"pre_inspection")).join("")}</select></label>
    </div>
    <label class="v32-toggle"><input type="checkbox" id="v32-show-obs" ${showObs?"checked":""}> 显示共享预计检测范围（P05–P95 观测层，允许单次检测高于上年）</label>
    <div class="metrics">
      ${metric(`${v32.as_of_year} 实测 PCI`, num(v32.y0,2))}
      ${metric(`${v32.as_of_year} 潜在初值 X`, num(v32.x0_mean,2), ` (${num(v32.x0_q05,1)}–${num(v32.x0_q95,1)})`, true)}
      ${metric(`${end.target_year} 无养护 X`, num(end.x_mean,2))}
      ${metric(`${end.target_year} 阈值风险 (<${num(v32.tau_crit,0)})`, `潜态 ${pct(end.x_risk)} / 检测 ${pct(end.y_risk)}`)}
    </div>
    ${legend([["无养护自然潜态 X",TEAL,"rule"], ...(hasApplied ? [["指定养护潜态 X",ORANGE,"rule"]] : []), ...(showObs ? [["无养护预计检测 Y (P05–P95)","#b7d3e6"], ...(hasApplied ? [["指定养护预计检测 Y (P05–P95)","#f6cfa6"]] : [])] : []), ["基年实测 Y","#1f2937","dot"]])}
    ${v32ScenarioChart(v32, showObs)}
    ${ivNotice}${supportWarn}
    <p class="caption-line">${esc(v32.observation_layer_note)} 交通增长 ${pct(v32.traffic_growth)}，模型拟合截至 ${v32.trained_through} 年，未自动套用试排方案。</p>
    ${table(["年份","无养护潜态 X (P05–P95)","指定养护 X (差值)",hasApplied ? "指定养护预计检测 Y (P05–P95)" : "无养护预计检测 Y (P05–P95)","无养护潜态风险",hasApplied ? "指定养护检测风险" : "无养护检测风险"], rows)}
    ${evRows.length ? `<details><summary>历史年度跃迁与养护证据明细 · ${evRows.length} 对</summary>${table(["跨年","标准 PCI 变化","证据分类","事件 / 线索","邻域同步"], evRows)}</details>` : ""}
  </div>`;
}
async function ensureStrip(s, version) {
  if (!s.strip) {
    const strip = await query("strip_map",{route_id:s.route,plan_id:s.plan});
    if (version!==revision) return;
    s.strip = strip;
  }
  const picked = s.strip.units.find(u=>u.segment_id===s.segment);
  const corridors = s.strip.corridors;
  if (picked) s.direction = picked.direction;
  if (!corridors.some(c=>c.direction===s.direction)) s.direction=corridors[0]?.direction;
  const lanes = corridors.filter(c=>c.direction===s.direction).map(c=>c.lane);
  s.lane = picked ? picked.lane : lanes.includes(s.lane) ? s.lane : lanes[0];
  const units = s.strip.units.filter(u=>u.direction===s.direction && u.lane===s.lane);
  s.units=units;
  let active=units.findIndex(u=>u.segment_id===s.segment);
  if (active<0 && units.length) {
    active = Math.floor(units.length/2);
    const assigned = units.map((u,i)=>u.treatment_id?i:-1).filter(i=>i>=0);
    if (assigned.length) active=assigned[Math.floor(assigned.length/2)];
  }
  s.index=active;
  s.segment=units[active]?.segment_id;
  return units[active];
}
function routeFilters(s) {
  const dirs = [...new Set(s.strip.corridors.map(c=>c.direction))];
  const lanes = s.strip.corridors.filter(c=>c.direction===s.direction).map(c=>c.lane);
  return `<div class="grid filters">${select("route","路线",routeOptions(),s.route)}
    ${select("direction","方向",dirs.map(v=>[v??"",label(directions,v) || "未提供"]),s.direction)}
    ${select("lane","车道",lanes.map(v=>[v??"",v ? `${v} 车道`:"未提供"]),s.lane)}</div>`;
}
function unitBand(u) {
  const tags = [label(structures,u.structure_category) || "结构待核",`PCI ${num(u.pci_standard_t,2)}`];
  if (u.safety_recheck) tags.push("安全复核");
  if (u.treatment_name) tags.push(u.treatment_name);
  return `<div class="unit-band"><div><b>${esc(extent(u))}</b><small>${esc(tags.join(" · "))}</small></div>
    <div class="moves"><button class="icon-only" data-move="-1" aria-label="上一单元" ${state.index<=0?"disabled":""}>${icon("arrow","back")}</button>
    <button class="icon-only" data-move="1" aria-label="下一单元" ${state.index===state.units.length-1?"disabled":""}>${icon("arrow")}</button></div>
    <button data-unit="${esc(u.segment_id)}">单元详情 ${icon("arrow")}</button></div>`;
}
async function forecastTab(s, version) {
  const u = await ensureStrip(s, version);
  if (version!==revision) return;
  const strip = !u ? note(s.strip.notice) :
    `<div id="strip" tabindex="0" aria-label="左右方向键选择单元，回车查看详情">${stripChart(s.units,s.index)}<div id="tip" hidden></div></div>
    ${legend([["PCI ≥ 95","#188269"],["90 – 95","#69b49c"],["低于 90","#de9851"],["桥隧",BLUE],["安全复核","#b54527","dot"],["处治","#8552a1","rule"]])}
    <p class="caption-line">${num(s.units.length)} 个单元 · ${esc(s.plan==="archived"?"归档方案":s.plan || "未选择方案")} · ${esc(s.strip.notice || "点击图中单元或用 ← → 切换，空白区间未覆盖。")}</p>${unitBand(u)}`;
  $("bench").innerHTML = `<section class="panel">${heading("route","线性路段图",badges(s.strip))}${routeFilters(s)}${strip}</section>
    ${u ? `<section id="prediction" class="panel">${loading("正在读取年度预测与情景轨迹…")}</section>`:""}`;
  if (!u) return;
  const stripEl = $("strip");
  stripEl.onpointermove = e=>{
    const item = s.units[e.target.dataset.index];
    $("tip").hidden = !item;
    if (!item) return;
    const rect = stripEl.getBoundingClientRect();
    $("tip").textContent = `${extent(item)} · PCI ${num(item.pci_standard_t,2)}`;
    $("tip").style.left = Math.min(rect.width-91,Math.max(91,e.clientX-rect.left))+"px";
  };
  stripEl.onpointerleave = ()=>$("tip").hidden=true;
  stripEl.onkeydown = e=>{
    if (e.key==="Enter") inspect(u.segment_id);
    if (["ArrowLeft","ArrowRight"].includes(e.key)) {
      e.preventDefault(); moveTo(s.index+(e.key==="ArrowLeft"?-1:1),true);
    }
  };
  const v32Seq = s.meta.project_id === ROAD ? (s.v32Seq = (s.v32Seq || 0) + 1) : null;
  const calls = [query("forecast",{route_id:s.route,segment_id:u.segment_id})];
  if (s.meta.project_id === ROAD) {
    calls.push(query("forecast_v3_2",{
      segment_id:u.segment_id,
      scenario:s.v32Scenario || "medium",
      treatment_id:s.v32Treatment || "",
      treatment_year:s.v32Treatment ? (s.v32Year || "2027") : "",
      timing:s.v32Timing || "pre_inspection"
    }).catch(()=>null));
  }
  const [data, v32] = await Promise.all(calls);
  if (version!==revision || (v32Seq !== null && v32Seq !== s.v32Seq)) return;
  s.v32Data = v32;
  const v32Html = s.meta.project_id === ROAD ? forecastV32Panel(v32, u, s) :
    note("外部导入项目仅保留本地实时预测，不借用默认路网的 prediction_v3_2 五年轨迹。");
  const legacyHtml = s.meta.project_id === ROAD ?
    `<details class="v32-legacy"><summary>旧版归档对照（prediction_v3_1 次年与 markov_5yr_v2_1 五年，独立口径未拼接）</summary>${forecastBody(data,u)}</details>` :
    forecastBody(data,u);
  $("prediction").innerHTML = heading("chart","路面性能预测",badges(v32?.status==="ok" ? v32 : data)) + v32Html + legacyHtml;
}
function moveTo(index, focus = false) {
  if (!state.units[index]) return;
  state.segment = state.units[index].segment_id;
  state.unit = null;
  openTab(state.tab,false,false);
  if (focus) requestAnimationFrame(()=>$("strip")?.focus({preventScroll:true}));
}

const fields = {pssi:"结构强度 PSSI",rut_depth_mm:"车辙深度",structural_strength_adequate:"结构强度充足性",base_intact:"基层完整性",
  original_asphalt_paving_thickness_cm:"原沥青铺筑厚度",untreated_severe_crack_or_pothole:"未处理重裂缝或坑槽",
  distress_within_recycling_depth:"病害是否在再生深度内",recycling_depth_mm:"再生深度",highway_grade:"公路等级",pavement_type:"路面类型",
  start_m:"起桩",end_m:"止桩",direction_code:"方向",lane_code:"车道",structure_category:"结构类别",area_m2:"面积",
  pci_standard_t:"标准 PCI",as_of_year:"检测年份",route_id:"路线编号",segment_id:"单元 ID"};
const fieldNames = ids => ids.map(k=>label(fields,k)).join("、");
const regions = {POS_FULL:"条件满足",POS_L1:"可备选",NEG:"硬条件不符",BND_L1_MISSING:"待补资料",BND_ADVISORY:"建议偏离",POS_PRETREAT:"需预处治"};
function matrix(rules) {
  if (!rules.decisions.length) return note(rules.notice || "当前单元没有可用的筛查记录。");
  const rows = rules.decisions.map(d=>{
    const blocked = d.region==="NEG";
    const l2 = blocked ? "—" : d.l2_verified ? "已核验" : d.l2_missing.length ? `待核 ${d.l2_missing.length} 项` : "待核验";
    const l3 = blocked ? "—" : d.l3_missing?.length ? `缺 ${d.l3_missing.length} 项` : "设计复核";
    return [`<span title="${esc(d.treatment_id)}">${esc(methodName(d.treatment_id))}</span>`,
      `<span class="tag ${blocked||d.region.startsWith("BND")?"warn":""}">${esc(label(regions,d.region))}</span>`,
      `${num(d.Bel_hard,2)} – ${num(d.Pl_hard,2)}<span class="band"><b style="width:${100*d.Bel_hard}%"></b><i style="width:${100*(d.Pl_hard-d.Bel_hard)}%"></i></span>`,
      `<span title="${esc(fieldNames(d.l2_missing))}">${l2}</span>`,l3];
  });
  return table(["工法","L1 初筛","Bel_hard / Pl_hard","L2 核验","L3 设计"],rows) +
    `<p class="caption-line">实色为硬条件信念下界，斜纹为不确定区间。L3 仍需按项目设计复核。</p>
    <details><summary>逐工法待核项与规则依据</summary>${rules.decisions.map(d=>`<article><h4>${esc(methodName(d.treatment_id))}</h4>
      <p class="fine">${esc(fieldNames(d.min_verification_set) || label(regions,d.region))}</p>
      ${details("判断记录",{obstacles:d.obstacles,advisory_deviations:d.advisory_deviations,pretreatment_codes:d.pretreatment_codes,l2_missing:d.l2_missing,l3_missing:d.l3_missing})}</article>`).join("")}</details>`;
}
function clausePanel(s) {
  const turn = s.turns.at(-1);
  const source = turn?.receipts.find(r=>r.tool_name==="search_domain_knowledge");
  if (!source) return "";
  const verified = source.result.cards.filter(c=>c.anchor_verified && c.standard);
  const cards = [...new Map(verified.map(c=>[c.source_locator,c])).values()];
  return `<section class="panel">${heading("book","本轮规范依据",badges(source))}
    ${cards.slice(0,3).map(c=>`<details><summary>《${esc(c.standard)}》 ${esc(c.clause_number || "")}</summary>
      <p class="excerpt">${esc(c.text)}</p><p class="fine">${esc(c.source_locator)}</p></details>`).join("")}
    <button class="link" data-turn="${turn.turn_idx}" data-ref="${esc(source.receipt_id)}">[${esc(source.receipt_id)}] 查看全部证据与原文位置 ${icon("arrow")}</button></section>`;
}
function orderBody(v) {
  if (v.notice) return note(v.notice);
  const curve = v.marginal_curve;
  const max = Math.max(1,...curve.map(p=>p.delta_U_hard)), y = scale(0,max,98,18);
  const graph = chart(125,"不同检测预算下的预期硬条件不确定度降幅",
    [0,.5,1].map(t=>horizontal(y(max*t),num(max*t,1),42,488)).join("")+
    curve.map((p,i)=>`<rect x="${72+i*110}" y="${y(p.delta_U_hard)}" width="50" height="${98-y(p.delta_U_hard)}" rx="3" fill="${i===3?TEAL:"#83c5ae"}"/>`+
      txt(97+110*i,116,wan(p.budget_yuan))+txt(97+110*i,y(p.delta_U_hard)-5,num(p.delta_U_hard,2))).join(""));
  return `<div class="tagline">${badges(v)}<span class="subtle">价格和通过率采用研究情景</span></div>
    <div class="metrics">${metric("检测支出",wan(v.spent_yuan))}${metric("覆盖单元",num(v.tested_units),"个")}${metric("不确定度降幅",num(v.delta_U_hard,2),"",true)}</div>
    ${v.omitted_units?note(`有 ${v.omitted_units} 个单元缺少桩号、路面类型或公路等级，未纳入本次组包。`,"diagnostic"):""}
    <h4>预期不确定度降幅 ΔU</h4>${graph}
    <details><summary>各档预算与边际收益</summary>${table(["预算","支出","ΔU","目标增量"],curve.map(p=>[wan(p.budget_yuan),wan(p.spent_yuan),num(p.delta_U_hard,2),num(p.marginal_objective,2)]))}</details>
    ${v.workorders.length?table(["单元","检测包","费用含进场 / 元"],v.workorders.map(o=>[peek(o.segment_id),esc(label(packages,o.package_id)),num(o.unit_cost_yuan+o.mobilisation_cost_yuan)])):note("当前预算与候选范围内没有入选检测包。")}`;
}
async function knowledgeTab(s, version) {
  const unit = await ensureStrip(s, version);
  if (version!==revision) return;
  $("bench").innerHTML = clausePanel(s)+`<section class="panel">${heading("book","工法适用性")}${routeFilters(s)}
    ${unit?unitBand(unit)+`<div id="rules">${loading("正在核对工法和现场资料…")}</div>`:note(s.strip.notice)}</section>
    <section class="panel">${heading("filter","补测组合优化",'<span class="tag">VoI</span>')}
      <form id="voi-form">${select("voi-route","补测范围",[["","全网"],...routeOptions()],s.voiRoute??s.route)}
        <label>补测预算 / 万元<input name="budget" type="number" required min="0.000001" step="any" value="${s.voiBudget??5}"></label><button class="primary">计算补测组合</button>
      </form>
      <div id="orders">${s.voi?(s.voiScope?details("本轮对话的补测范围与参数",s.voiScope):"")+orderBody(s.voi):'<p class="fine">按路线共享进场费，比较检测包对不确定度的预期改善。</p>'}</div>
    </section>`;
  if (!unit) return;
  const detail = s.unit?.segment_id===unit.segment_id ? s.unit : await query("unit/"+enc(unit.segment_id),{plan_id:s.plan});
  if (version!==revision) return;
  s.unit = detail;
  $("rules").innerHTML = `<div class="minor-title">硬条件支持区间 ${badges(s.unit.rules)}</div>`+matrix(s.unit.rules);
  const missing = s.unit.rules.min_verification_set;
  if (missing.length) $("rules").insertAdjacentHTML("beforeend",note("待核项目包括 "+fieldNames(missing.slice(0,6))+(missing.length>6?"等。":"。"),"caption-line"));
}
async function optimizeTests(form) {
  const s = state, version=revision;
  s.voiBudget = +form.elements.budget.value;
  s.voiRoute = $("voi-route").value;
  form.querySelector("button").disabled=true;
  $("orders").innerHTML=loading("正在求解补测组合与边际收益…");
  try {
    const result = await query("voi",{budget_yuan:Math.round(s.voiBudget*1e6)/100,route_ids:s.voiRoute,refresh:true});
    if (version===revision) {
      s.voi=result;
      s.voiScope=null;
      $("orders").innerHTML=orderBody(result);
    }
  } catch(e) { if (version===revision) $("orders").innerHTML=note(e.message,"error"); }
  finally { form.querySelector("button").disabled=false; }
}

const regimes = [["W_ordinal","序权"],["W_uniform","均匀权重"],["W_interval","区间权重"]];
function ranking(data) {
  if (!data.rankings.length) return note(data.notice);
  const rows = data.rankings.map(r=>[peek(r.segment_id),num(r.expected_rank,2),num(r.expected_mri,2),
    `${pct(r.p_top_k)}<span class="prob"><i style="width:${r.p_top_k*100}%"></i></span>`,
    `<span class="tag ${r.stability==="CONTESTED"?"warn":""}">${label({CONTESTED:"有争议",STABLE:"稳定",DEFER:"暂缓"},r.stability)}</span>`]);
  const ranks = Array.from({length:Math.min(10,data.candidate_pool_size)},(_,i)=>i);
  const distribution = table(["单元",...ranks.map(i=>`第 ${i+1} 名`)],data.rankings.map(r=>[peek(r.segment_id),
    ...ranks.map(i=>`<span class="density" style="--p:${r.rank_acceptability[i]}">${pct(r.rank_acceptability[i])}</span>`)]));
  return `<div class="minor-title">${data.candidate_pool_size} 个候选 · ${num(data.samples)} 次抽样 ${badges(data)}</div>`+
    table(["单元","期望名次","期望 MRI",`前 ${data.top_k} 概率`,"稳定性"],rows)+
    `<details><summary>各名次可接受概率 · 前 ${ranks.length} 名</summary>${distribution}<p class="fine">每格为该单元落在对应名次的抽样比例。随机种子 ${data.seed}。</p></details>`+
    `<details><summary>争议单元 · ${data.contested_units.length} 个</summary><div class="flex">${data.contested_units.map(peek).join("")||"当前范围未出现争议名次。"}</div></details>`;
}
async function loadRank(s, version) {
  const id = ++s.rankSeq;
  $("rankings").innerHTML=loading("正在计算候选池的排名可接受概率…");
  try {
    const r = await query("smaa",{route_id:s.rankRoute,weight_regime:s.weight,top_k:s.topK});
    if (version===revision && id===s.rankSeq) $("rankings").innerHTML=ranking(r);
  } catch(e) { if (version===revision && id===s.rankSeq) $("rankings").innerHTML=note(e.message,"error"); }
}
function paretoGraph(data) {
  if (!data.points.length) return note(data.notice);
  const points = data.points;
  const key = state.axis || "net_benefit_m2", money = Math.max(...points.map(p=>p.budget_yuan));
  const values = points.map(p=>p[key]).filter(v=>v!=null);
  if (!values.length) return note("当前台账未分列该指标，可切换为风险覆盖。");
  const max = Math.max(1,...values)*1.08, min = Math.min(0,...values);
  const x = scale(0,money,60,469), y = scale(min,max,150,14);
  const axes = Array.from({length:5},(_,i)=>{
    const a = i/4;
    return horizontal(y(min+(max-min)*a),num(min+(max-min)*a),60,469)+txt(x(a*money),168,num(a*money/10000,1));
  }).join("");
  const grid = ["allow_gap_bridging","pure_candidates"].map((gap,i)=>{
    const rows = points.filter(p=>p[key]!=null && p.plan_id==="archived" && p.gap_mode===gap);
    return polyline(rows.map(p=>`${x(p.budget_yuan)},${y(p[key])}`),i?BLUE:TEAL);
  }).join("");
  const dots=points.filter(p=>p[key]!=null).map(p=>{
    const saved=p.plan_id!=="archived";
    return dot(x(p.budget_yuan),y(p[key]),saved?ORANGE:p.gap_mode==="pure_candidates"?BLUE:TEAL,saved?6:3.6,`${p.plan_id} · ${wan(p.budget_yuan)} · ${num(p[key],2)} m²`);
  }).join("");
  return chart(179,"投资组合预算与情景效益散点图",axes+grid+dots)+
    legend([...(state.archive?[["归档 · 允许过渡",TEAL],["归档 · 纯候选",BLUE]]:[]),["已保存方案",ORANGE,"dot"]])+
    `<p class="caption-line">横轴为预算上限（万元），纵轴为${key==="net_benefit_m2"?"情景净效益（等效 m²）":"风险覆盖（风险加权 m²）"}。</p>
    <details><summary>按执行模式核对 ${points.length} 个方案点</summary>${table(["来源","模式","预算","支出","净效益","风险覆盖"],points.map(p=>[esc(p.plan_id),badges(p),wan(p.budget_yuan),wan(p.spend_yuan),num(p.net_benefit_m2,1),num(p.delta_risk_m2,1)]))}</details>`;
}

function solveForm(s) {
  const c={...s.constraints,...s.solveDraft};
  const budget=c.budget_yuan!=null ? c.budget_yuan/10000 : s.meta.project_id===ROAD && !s.solveDraft ? 473 : "";
  const checked = (name,choices,selected) => `<div class="choices">${choices.map(([id,title])=>`<label><input type="checkbox" name="${name}" value="${esc(id)}" ${selected?.includes(id)?"checked":""}>${esc(title)}</label>`).join("")}</div>`;
  const methods = Object.entries(s.catalog).filter(([id])=>s.priced.includes(id) || c.excluded_treatments?.includes(id));
  return `<form id="solve">
    <div class="grid"><label>路面预算 / 万元<input name="budget" type="number" step="any" min="0.000001" placeholder="请输入预算" value="${budget}" required></label>
    ${select("cost_basis","参考价口径",[["hi","上限价"],["mid","中位价"],["lo","下限价"]],c.cost_basis)}</div>
    <fieldset><legend>计算路线 · 未勾选时覆盖全网</legend>${checked("route_ids",routeOptions(),c.route_ids)}</fieldset>
    <fieldset><legend>排除工法</legend>${checked("excluded_treatments",methods,c.excluded_treatments)}</fieldset>
    <div class="grid">${select("gap_mode","连片方式",[["allow_gap_bridging","允许过渡单元"],["pure_candidates","仅候选单元"]],c.gap_mode)}
      <label><span>抗滑权重增量　<output id="tilt">${num(c.skid_priority_tilt??0,2)}</output></span><input type="range" name="skid_priority_tilt" min="0" max="${Math.max(1,c.skid_priority_tilt || 0)}" step="0.05" value="${c.skid_priority_tilt || 0}"></label></div>
    <details><summary>安全策略、路线限额与施工长度</summary>
      <div class="grid">
      ${select("safety_policy","安全策略",[["mandatory_preempt","安全优先"],["unconstrained_tradeoff","自由权衡"]],c.safety_policy)}
      ${select("weight_regime","求解权重",regimes,c.weight_regime)}
      <label>单路线预算占比上限<input type="number" name="route_equity_cap" min="0.0001" max="1" step="any" required value="${c.route_equity_cap??1}"></label>
      <label>安全预留占比上限<input type="number" name="safety_budget_cap_ratio" min="0" max="1" step="any" required value="${c.safety_budget_cap_ratio??.35}"></label>
      <label>最小施工长度 / m<input type="number" name="min_length_override_m" min="0" step="any" placeholder="按工法默认值" value="${c.min_length_override_m??""}"></label>
      <label>Bel_eff 下限<input type="number" name="bel_eff_threshold" min="0" max="1" step="any" required value="${c.bel_eff_threshold??0}"></label>
      </div></details>
    <button type="submit" class="primary" ${busy?"disabled":""}>${icon("filter")}实时求解连片方案</button>
  </form><div id="solve-result"></div>`;
}
function solveValues(form, edited) {
  const f = new FormData(form);
  const data = {...state.solveDraft};
  const budget = f.get("budget");
  if (budget!=="" && +budget===state.constraints.budget_yuan/10000) delete data.budget_yuan;
  else data.budget_yuan = budget==="" ? null : Math.round(+budget*1e6)/100;
  if (!edited || edited==="budget") return data;
  if (["route_ids","excluded_treatments"].includes(edited)) data[edited]=f.getAll(edited);
  else if (["skid_priority_tilt","safety_budget_cap_ratio","route_equity_cap","min_length_override_m","bel_eff_threshold"].includes(edited))
    data[edited]=f.get(edited)==="" ? null : +f.get(edited);
  else data[edited]=f.get(edited);
  return data;
}
async function solvePortfolio(form) {
  if (busy) return;
  const s=state;
  s.solveDraft=solveValues(form);
  busy=true;
  updateControls();
  $("solve-result").innerHTML=loading("正在计算 SMAA、寿命周期费用和连续施工窗口…");
  try {
    const r = await api(projectURL("solve_portfolio",{session_id:s.sid}),s.solveDraft);
    if (!r.result.plan_id) {
      const reason = r.result.solver_status==="infeasible" ? "当前约束无法组成非空方案。" : "本次计算未得到可核验的方案。";
      s.solveMessage = `<div class="diagnostic">${badges(r)}<p>${reason}${esc(r.result.relaxation_suggestions.join(""))}</p>
        ${details("查看求解诊断",r.result.conflict)}</div>`;
    } else {
      s.latest=r.result.plan_id;
      selectedPlan(s.latest);
      s.compare=null;
      await loadPlans();
      s.constraints=(await api(sessionURL(""))).constraints;
      s.solveDraft=null;
      constraints();
      s.solveMessage=`<div class="notice">${badges(r)}<p>${esc(r.summary)}</p></div>`;
      toast(r.summary);
    }
  } catch(e) { s.solveMessage=note(e.message,"error"); }
  finally {
    busy=false;
    updateControls();
    if (s.tab==="optimization") {
      $("solve-result").innerHTML=s.solveMessage;
      if (s.latest) await refreshPlan(s,revision);
      $("solve-result")?.scrollIntoView({block:"nearest"});
    } else openTab(s.tab,false,false);
  }
}
async function refreshPlan(s,version) {
  const id = ++s.plotSeq;
  const selection = planOptions();
  const [data,ledger] = await Promise.all([query("pareto"), s.plan?query("ledgers/01",{plan_id:s.plan,limit:1000}):null]);
  if (version!==revision || id!==s.plotSeq) return;
  s.pareto=data;
  $("pareto").innerHTML=paretoGraph(data);
  const plan = s.plans.find(p=>p.plan_id===s.plan);
  $("sections").innerHTML = heading("route","连片施工段",selection.length?`<select id="section-plan" aria-label="施工段方案">${selection.map(([id,label])=>option(id,label,s.plan)).join("")}</select>`:"")+
    (ledger?`<div class="tagline">${badges(plan || ledger)}<span class="subtle">${ledger.row_count} 个施工段</span>${action("ledgers","完整台账","book")}</div>`+
     (plan?`<div class="metrics">${metric("路面支出",wan(plan.spend_yuan))}${metric("预算结余",wan(plan.budget_yuan-plan.spend_yuan))}${metric("安全覆盖",plan.safety_covered,"个")}</div>`:"")+
     table(["编号","路线 / 车道","桩号","工法","长度 / m","支出 / 元"],ledger.rows.map(o=>[esc(o.section_id),`${esc(routeName(o.route_id))} · ${esc(o.lane)}`,esc(o.station_range),esc(o.treatment_name),num(o.length_m,1),num(o.total_cost_yuan,2)])):note("求解后将在此列出连续施工段。"));
}
async function optimizationTab(s, version) {
  s.rankRoute ??= s.constraints.route_ids.length===1?s.constraints.route_ids[0]:"";
  s.weight ??= s.constraints.weight_regime;
  s.topK ??= 10;
  $("bench").innerHTML = `<section class="panel">${heading("filter","连片方案试算",'<span class="tag">MILP · 本地求解</span>')}${solveForm(s)}</section>
    <section class="panel">${heading("chart","预算与效益 · Pareto",`<select id="axis" aria-label="效益指标">${option("net_benefit_m2","净效益",s.axis)}${option("delta_risk_m2","风险覆盖",s.axis)}</select>`)}<div id="pareto">${loading("读取方案点…")}</div></section>
    <section class="panel" id="sections">${loading("正在读取方案台账…")}</section>
    <section class="panel">${heading("stack","优先排序",'<span class="tag">SMAA-2</span>')}
      <div class="grid filters">${select("rank-route","候选范围",[["","全网"],...routeOptions()],s.rankRoute)}${select("regime","权重",regimes,s.weight)}
      ${select("top-k","前 K 名",[...new Set([3,5,10,20,50,s.topK])].sort((a,b)=>a-b).map(k=>[k,k]),s.topK)}</div><div id="rankings"></div></section>`;
  if (busy) $("solve-result").innerHTML=loading("正在处理当前任务…");
  else $("solve-result").innerHTML=s.solveMessage || "";
  await Promise.all([refreshPlan(s,version),loadRank(s,version)]);
}
function selectedPlan(id) {
  if (id!==state.plan) state.solveMessage="";
  state.plan=id;
  state.ledger="01";
  state.strip=null;
  state.unit=null;
}
async function compareTab(s, version) {
  const opts=planOptions();
  if (opts.length<2) {
    $("bench").innerHTML = empty("还需要一个对照方案","请在当前项目下保存两版方案，或选择归档方案与实算方案进行对比。",action("optimization","前往试算"));
    return;
  }
  const [a,b]=s.compare || [opts.at(-2)[0],opts.at(-1)[0]];
  $("bench").innerHTML=`<section class="panel">${heading("split","多方案对比",'<span class="subtle">差值 = 方案 B − 方案 A</span>')}
    <div class="grid">${select("plan-a","方案 A",opts,a)}${select("plan-b","方案 B",opts,b)}</div><div id="diff">${loading("正在按单元和施工范围匹配…")}</div></section>`;
  if (a===b) { $("diff").innerHTML=note("请选择两个不同的方案。"); return; }
  const d=await query("plans/compare",{plan_a:a,plan_b:b});
  if (version!==revision) return;
  const metrics=[["路面支出 / 元","cost_yuan",2],["风险覆盖 / m²","risk_m2",2],["安全覆盖 / 个","safety_covered",0],["施工段 / 段","sections",0]];
  $("diff").innerHTML=`<div class="minor-title">工程量与费用 ${badges(d)}</div>`+
    table(["指标","方案 A","方案 B","变化"],metrics.map(([name,k,n])=>[name,num(d.before[k],n),num(d.after[k],n),plus(d.after[k]-d.before[k],n)]))+
    `<div class="metrics">${metric("新增单元",d.added_units.length)}${metric("取消单元",d.removed_units.length)}${metric("变更工法",d.method_changed_units.length)}</div>
    <h4>取消原因</h4>${d.removed_units.length ? table(["单元","原因"],d.removed_units.map(sid=>[peek(sid),esc(label(reasons,d.cancellation_reasons[sid]))])):note("方案 B 保留了方案 A 的全部单元。")}
    <h4>新增单元</h4><div class="flex">${d.added_units.map(peek).join("")||"无新增"}</div>
    <h4>工法调整</h4>${d.method_changed_units.length?table(["单元","原工法","新工法"],d.method_changed_units.map(r=>[peek(r.segment_id),esc(methodName(r.previous)),esc(methodName(r.current))])):note("保留单元的工法未变化。")}`;
}
function download(url, title) {
  return `<a class="btn" download href="${esc("/api/v4"+url)}">${icon("download")}${esc(title)}</a>`;
}
function ledgerURL(id,params) {
  return projectURL("ledgers/"+id,{plan_id:state.plan,...params});
}
async function previewLedger(s, id, sheet) {
  const version=revision, seq=++s.ledgerSeq;
  s.ledger=id;
  all("[data-ledger]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.ledger===id));
  $("preview").innerHTML=loading("正在读取台账…");
  const d=await api(ledgerURL(id,{limit:50,sheet}));
  if (version!==revision || seq!==s.ledgerSeq) return;
  $("preview").innerHTML=`<div class="minor-title">台账 ${esc(id)} · 共 ${num(d.row_count)} 行${badges(d)}</div>`+
    (d.sheets.length?select("sheet","工作表",d.sheets.map(x=>[x,x]),d.sheet):"") +
    (d.rows.length?table(d.columns,d.rows.map(r=>d.columns.map(k=>esc(r[k])))):note("该台账当前没有记录。"))+
    (d.row_count>d.rows.length ? note("仅预览前 50 行，下载可查阅全部记录。","fine") : "");
}
async function ledgersTab(s,version) {
  if (!s.plan) {
    $("bench").innerHTML=empty("尚无可交付的方案","完成一次连片试算后，可查阅六张工程台账和年度建议报告。",action("optimization","试算方案"));
    return;
  }
  const d=await query("ledgers",{plan_id:s.plan});
  if (version!==revision) return;
  const links=d.ledgers.map(item=>`<div class="ledger"><button data-ledger="${item.ledger_id}"><code>${item.ledger_id}</code>${esc(item.label)}
    <span class="ext">${esc(item.filename.split(".").at(-1).toUpperCase())}</span></button>${download(ledgerURL(item.ledger_id,{download:1}),"下载")}</div>`).join("");
  const report = ext=>path(sessionURL("/export_report"),{format:ext,plan_id:s.plan,download:1});
  $("bench").innerHTML=`<section class="panel">${heading("book","工程台账",`<select id="ledger-plan" aria-label="台账方案">${planOptions().map(([id,label])=>option(id,label,s.plan)).join("")}</select>`)}
    ${links}<div id="preview"></div></section><section class="panel">${heading("stack","年度养护建议报告")}
    ${s.plan==="archived" ? note("归档方案提供原始六表。选择本项目实算方案后可生成年度建议。")+action("optimization","前往试算") :
      `<div class="flex"><button data-report="html">预览 HTML</button><button data-report="md">预览 Markdown</button>${download(report("md"),".md")}${download(report("html"),".html")}</div>
      <div id="report-preview"></div>`}</section>`;
  await previewLedger(s,s.ledger || "01");
}
async function previewReport(ext) {
  const el=$("report-preview");
  const href=path("/api/v4"+sessionURL("/export_report"),{format:ext,plan_id:state.plan});
  if (ext==="html") {
    el.innerHTML=`<iframe title="年度养护建议报告" src="${esc(href)}"></iframe>`;
    return;
  }
  el.innerHTML=loading("正在复核六张台账…");
  const r=await fetch(href);
  const body=await r.text();
  if (r.ok && !el.querySelector("iframe")) el.innerHTML=`<pre>${esc(body)}</pre>`;
  else if (!r.ok) el.innerHTML=note(JSON.parse(body).detail,"error");
}

function showImport() {
  sidebar(false);
  $("upload").reset();
  $("upload").hidden=false;
  $("mapping").hidden=true;
  $("import-error").textContent="";
  $("onboard").showModal();
}
async function uploadFile() {
  const form=$("upload"), file=$("file").files[0];
  if (!file) return;
  const data=new FormData();
  data.append("file",file);
  const result=await api("/projects/upload",data);
  const p=result.proposal, info=p.profile;
  let issues=p.ambiguities.map(item=>item.replace("confirm standard PCI, not repaired PCI","请确认是标准 PCI，排除修补口径")
    .replace("confirm stake unit (assumed m)","请确认桩号单位，暂按米处理").replace("multiple source columns","多个源列对应同一字段"));
  if (p.missing_fields.length) issues.push(`待映射 ${fieldNames(p.missing_fields)}`);
  const options=result.canonical_fields.map(k=>option(k,fields[k] || k)).join("");
  const rows=info.columns.map((col,i)=>[esc(col),num(info.missingness[col]),
    `<input aria-label="${esc(col)} 对应字段" list="canonical" name="field-${i}" value="${esc(p.mapping[col] || "")}" placeholder="不导入">`,
    `<select aria-label="${esc(col)} 桩号单位" name="unit-${i}" ${["start_m","end_m"].includes(p.mapping[col])?"":"hidden"}>${["m","km","K+m"].map(v=>option(v,v,p.unit_hints[col])).join("")}</select>`]);
  form.hidden=true;
  const mapping=$("mapping");
  mapping.hidden=false;
  mapping.innerHTML=`<h3>${esc(p.file_path)} · ${info.row_count} 行 · ${info.columns.length} 列</h3>
    <p>重复 ${info.duplicate_rows} 行，主键冲突 ${info.conflicting_rows} 行。请核对标准字段与桩号单位，字段留空表示跳过。</p>
    ${issues.length ? note(issues.join("　"),"diagnostic"):""}
    <div class="grid"><label>新项目 ID<input name="project" required maxlength="96" placeholder="如 north_2026" value="${esc(file.name.replace(/\.[^.]+$/,"").replace(/[^\p{L}\p{N}_-]/gu,"_").slice(0,96))}"></label>
    ${select("grade","缺少等级列时使用",[["","不设置"],["expressway","高速公路"],["class_1","一级公路"],["class_2","二级公路"],["class_3","三级公路"],["class_4","四级公路"]])}</div>
    <datalist id="canonical">${options}</datalist>
    ${table(["原始列","缺失","标准字段","单位"],rows)}
    <details><summary>本地单价、寿命与其他项目参数</summary>
    <label>项目参数 JSON<textarea name="overrides" rows="4" placeholder='{"cost_overrides":{"TRT_MICRO_SURFACING":{"price_lo":35,"price_mid":37,"price_hi":40,"life_years":[4,5]}}}'></textarea></label></details>
    <div class="options"><button type="button" data-action="reupload">重新选表</button><button class="primary">确认映射并创建独立项目</button></div>`;
  mapping.oninput=e=>{
    if (!e.target.name.startsWith("field-")) return;
    const i=e.target.name.slice(6);
    mapping.elements["unit-"+i].hidden=!["start_m","end_m"].includes(e.target.value);
  };
  mapping.onsubmit=e=>{
    e.preventDefault();
    importStep(mapping,async()=>{
      const formData=new FormData(mapping);
      const id=formData.get("project").trim();
      const overrides=JSON.parse(formData.get("overrides").trim() || "{}");
      if (!overrides || typeof overrides!=="object" || Array.isArray(overrides)) throw new Error("项目参数应为 JSON 对象。");
      if (formData.get("grade")) overrides.highway_grade=formData.get("grade");
      const columns=Object.create(null), hints=Object.create(null);
      info.columns.forEach((col,i)=>{
        const key=formData.get(`field-${i}`).trim();
        if (key) columns[col]=key;
        if (["start_m","end_m"].includes(key)) hints[col]=formData.get(`unit-${i}`);
      });
      overrides.unit_hints=hints;
      const meta=await api(`/projects/${enc(id)}/confirm_mapping`,{staging_token:result.staging_token,mapping:columns,metadata_overrides:overrides});
      $("onboard").close();
      projects=(await api("/projects")).projects;
      await chooseProject(meta.project_id);
      toast(`已导入 ${meta.project_id}，共 ${num(meta.unit_count)} 个单元。`);
    });
  };
}
async function importStep(form, fn) {
  const submit=form.querySelector(".primary");
  $("import-error").textContent="";
  submit.disabled=true;
  try { await fn(); }
  catch(e) { $("import-error").textContent=e.message; $("import-error").scrollIntoView({block:"nearest"}); }
  finally { submit.disabled=false; }
}
const tabs={forecast:forecastTab,knowledge:knowledgeTab,optimization:optimizationTab,compare:compareTab,ledgers:ledgersTab};
async function openTab(tab, show=false, reset=true) {
  const s=state, version=++revision;
  s.tab=tab;
  if (show) showView("science");
  $("bench").setAttribute("aria-labelledby","tab-"+tab);
  all("[data-tab]").forEach(b=>{
    const active=b.dataset.tab===tab;
    b.setAttribute("aria-selected",active);
    b.tabIndex=active?0:-1;
  });
  if (reset) $("bench").scrollTop=0;
  if (!s.meta?.unit_count) {
    $("bench").innerHTML=(tab==="knowledge"?clausePanel(s):"")+empty("当前项目没有工程数据","可直接在对话中讨论规范和工法。导入检测表后，即可查看本项目的路况、预测和养护方案。",action("import","导入地区数据","upload"));
    return;
  }
  if (reset) $("bench").innerHTML=loading("正在读取当前项目…");
  try { await tabs[tab](s,version); }
  catch(e) { if (version===revision) $("bench").innerHTML=note(e.message,"error"); }
}
async function click(e) {
  const b=e.target.closest("button,[data-index]");
  if (!b || b.disabled) return;
  const d=b.dataset;
  if (d.close!=null) b.closest("dialog").close();
  else if (d.view) {
    showView(d.view);
    if (d.view==="science" && !$("bench").hasChildNodes()) await openTab(state.tab);
  }
  else if (d.tab) openTab(d.tab,true);
  else if (d.task!=null) {
    const [,,message,followup]=tasks()[+d.task];
    await send(message,followup==="compare");
  }
  else if (d.ref) evidence(+d.turn,d.ref);
  else if (d.index!=null) moveTo(+d.index);
  else if (d.move) moveTo(state.index+Number(d.move));
  else if (d.unit) await inspect(d.unit);
  else if (d.ledger) await previewLedger(state,d.ledger);
  else if (d.report) await previewReport(d.report);
  else if (d.action==="import") showImport();
  else if (d.action==="reupload") {
    $("mapping").hidden=true; $("upload").hidden=false; $("import-error").textContent="";
  }
  else if (Object.hasOwn(tabs,d.action)) {
    $("drawer").close();
    if (d.plan) selectedPlan(d.plan);
    openTab(d.action,true);
  }
}
document.addEventListener("click",e=>click(e).catch(err=>toast(err.message)));
$("tabs").onkeydown=e=>{
  const buttons=all("[data-tab]");
  const current=buttons.indexOf(document.activeElement);
  if (current<0 || !["ArrowRight","ArrowLeft","Home","End"].includes(e.key)) return;
  e.preventDefault();
  const next=e.key==="Home"?0:e.key==="End"?buttons.length-1:(current+(e.key==="ArrowRight"?1:-1)+buttons.length)%buttons.length;
  buttons[next].focus(); buttons[next].click();
};
$("bench").addEventListener("change",e=>{
  const s=state, id=e.target.id, value=e.target.value;
  if (["route","direction","lane"].includes(id)) {
    if (id==="route") setRoute(value);
    else {
      s[id]=value || null;
      if (id==="direction") s.lane=null;
      s.segment=null;
      s.unit=null;
    }
    openTab(s.tab,false,false);
  } else if (["rank-route","regime","top-k"].includes(id)) {
    s.rankRoute=$("rank-route").value; s.weight=$("regime").value; s.topK=+$("top-k").value;
    loadRank(s,revision);
  } else if (id==="axis") {
    s.axis=value;
    if (s.pareto) $("pareto").innerHTML=paretoGraph(s.pareto);
  } else if (id==="plan-a" || id==="plan-b") {
    s.compare=[$("plan-a").value,$("plan-b").value];
    openTab("compare",false,false);
  } else if (id==="section-plan" || id==="ledger-plan") {
    selectedPlan(value);
    if (id==="ledger-plan") openTab("ledgers");
    else refreshPlan(s,revision).catch(e=>toast(e.message));
  } else if (id==="sheet") previewLedger(s,"06",value).catch(e=>toast(e.message));
  else if (id==="v32-show-obs") {
    s.v32ShowObs = e.target.checked;
    if (s.v32Data && $("prediction")) {
      const card = $("prediction").querySelector(".v32-card");
      if (card) card.outerHTML = forecastV32Panel(s.v32Data, s.units[s.index], s);
    }
  } else if (["v32-scenario","v32-treatment","v32-year","v32-timing"].includes(id)) {
    if (id==="v32-scenario") s.v32Scenario = value;
    if (id==="v32-treatment") s.v32Treatment = value;
    if (id==="v32-year") s.v32Year = value;
    if (id==="v32-timing") s.v32Timing = value;
    const u = s.units?.[s.index], ver = revision, seq = (s.v32Seq = (s.v32Seq || 0) + 1);
    if (u && s.meta.project_id === ROAD) {
      query("forecast_v3_2",{
        segment_id:u.segment_id,
        scenario:s.v32Scenario || "medium",
        treatment_id:s.v32Treatment || "",
        treatment_year:s.v32Treatment ? (s.v32Year || "2027") : "",
        timing:s.v32Timing || "pre_inspection"
      }).then(v32=>{
        if (ver===revision && seq===s.v32Seq && $("prediction")) {
          s.v32Data = v32;
          const card = $("prediction").querySelector(".v32-card");
          if (card) card.outerHTML = forecastV32Panel(v32, u, s);
        }
      }).catch(err=>toast(err.message));
    }
  }
});
$("bench").addEventListener("input",e=>{
  if (e.target.name==="skid_priority_tilt") $("tilt").textContent=num(e.target.value,2);
  if (e.target.form?.id==="solve") state.solveDraft=solveValues(e.target.form,e.target.name);
});
$("bench").addEventListener("submit",e=>{
  e.preventDefault();
  if (e.target.id==="solve") solvePortfolio(e.target).catch(err=>toast(err.message));
  if (e.target.id==="voi-form") optimizeTests(e.target);
});
$("menu-button").onclick=()=>sidebar(!$("sidebar").classList.contains("open"));
$("scrim").onclick=()=>sidebar(false);
document.addEventListener("keydown",e=>{ if (e.key==="Escape") sidebar(false); });
$("project").onchange=e=>chooseProject(e.target.value);
$("new-session").onclick=()=>chooseProject(state.meta.project_id,true);
$("sessions").onchange=e=>chooseProject(state.meta.project_id,false,e.target.value);
$("import-button").onclick=showImport;
$("upload").onsubmit=e=>{ e.preventDefault(); importStep(e.target,uploadFile); };
$("composer").onsubmit=e=>{ e.preventDefault(); send($("message").value.trim()); };
$("message").oninput=e=>{
  e.target.style.height="auto";
  e.target.style.height=Math.min(140,e.target.scrollHeight)+"px";
  updateControls();
};
$("message").onkeydown=e=>{
  if (e.key==="Enter" && !e.shiftKey && !e.isComposing && e.keyCode!==229) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
};
try {
  const [data]=await Promise.all([api("/projects"),health()]);
  projects=data.projects;
  await chooseProject(projects.find(m=>m.project_id===ROAD)?.project_id || projects[0].project_id);
} catch(e) { $("feed").innerHTML=note(e.message,"error"); }
