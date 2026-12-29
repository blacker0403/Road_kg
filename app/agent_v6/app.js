import { renderBudgetReview, renderLibraryHistory, artifactTitle, preferredPlan, conflictLabels, memoryDescription, memoryGuidance, panelLabels, renderPanel, renderResearchSummary, selectedTurn, sourceLabel, turnArtifacts } from "./artifact_views.js";
import { baselineQuestion, openBaselineCheck } from "./baseline_dialog.js";
import { renderMarkdown } from "./markdown.js";
import { openBatchImportDialog } from "./batch_import_dialog.js";
import { dialogContent, openManageDialog, openMaterialsDialog, openParametersDialog, openTablesDialog, request, setHostToken } from "./project_dialogs.js";

const $ = (selector) => document.querySelector(selector);
let narrow, shell, input;
const state = {
  health: null,
  projects: [],
  trash: [],
  sessions: [],
  projectId: null,
  sessionId: null,
  snapshot: null,
  panelId: null,
  busy: false,
  chatInFlight: false,
  polling: false,
  revision: 0,
  profileRevision: 0,
  forecastRevision: 0,
  forecastModel: null,
};

const tasks = [
  ["database", "盘点实测覆盖", "盘点项目实测覆盖和缺测状态"],
  ["book", "核对规范条款", "查询微表处规范条款"],
  ["stack", "查阅历史案例", "查看历史养护案例"],
  ["filter", "筛查与补测", "筛查工法并给出补测优先级"],
  ["chart", "五年 PCI 预测", "做五年 PCI 预测"],
  ["route", "一年期养护项目库", "按当前项目参数试编一年期养护项目库，列出年度上限、施工段、支出与待核项"],
  ["route", "五年期养护项目库", "按当前项目参数试编五年养护规划，逐年列出施工段、支出与待核需求"],
  ["route", "方案与预算", "生成方案和预算比较"],
  ["pin", "记录工程备注", "备注：请现场复核路面排水情况"],
  ["check", "委托证据审校", "委托审校当前证据"],
];

function make(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", `#icon-${name}`);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}

function button(label, className, handler) {
  const node = make("button", label, className);
  node.type = "button";
  node.addEventListener("click", (event) => {
    event.stopPropagation();
    handler();
  });
  return node;
}

function api(path, body) {
  return request(path.slice(1), body);
}

function feedback(message = "", error = false) {
  const bar = $("#feedback");
  bar.hidden = !message;
  bar.classList.toggle("error", error);
  bar.textContent = message;
}

function report(error) {
  feedback(error.message || "操作未完成，请稍后重试。", true);
}

function setBusy(busy) {
  state.busy = busy;
  const noProject = !state.projectId;
  for (const control of document.querySelectorAll("#manage-project, #import-project")) control.disabled = busy;
  const controls = "#new-session, #history-new, #mode-select, #project-select, #session-select, #stack-profile, " +
    "#forecast-version, #decision-version, #forecast-model-train, " +
    "#project-parameters, #project-materials, #project-tables, #project-libraries, #project-baselines, #history-compare";
  $("#rename-session").disabled = busy || !state.sessionId;
  for (const control of document.querySelectorAll(controls)) control.disabled = busy || noProject;
  const readOnly = Boolean(state.snapshot?.read_only);
  for (const control of document.querySelectorAll("#send, #quick-toggle, #include-ancillary, .starter")) {
    control.disabled = busy || noProject || readOnly;
  }
  input.disabled = noProject || readOnly;
  $("#history-banner").hidden = !readOnly;
  $("#history-reason").textContent = state.snapshot?.read_only_reason || "";
  $("#composer").setAttribute("aria-busy", String(busy));
}

async function exclusive(operation) {
  if (state.busy) return;
  setBusy(true);
  feedback();
  try {
    await operation();
  } catch (error) {
    report(error);
  } finally {
    setBusy(false);
    updateStatus();
  }
}

function updateStatus() {
  if (!state.health) return;
  const usage = state.snapshot?.llm_usage || state.health.llm_usage;
  const offline = $("#mode-select").value === "offline";
  const ready = offline || state.health.qwen_ready;
  const mode = offline ? "离线演示" : ready ? "内网 Qwen4" : "Qwen4 未就绪";
  const pill = $("#status-pill");
  const unlimited = usage.max_calls == null;
  pill.textContent = unlimited
    ? `${mode} · 已用 ${usage.used ?? 0} 次`
    : `${mode} · ${usage.used ?? "—"}/${usage.max_calls}`;
  pill.classList.toggle("unavailable", !ready);
  pill.title = unlimited
    ? "本地部署模型，不限调用次数（仅本地审计计数）"
    : "内网模型已用调用次数 / 额度上限";
  $("#mode-help").textContent = !state.projectId ? "请先恢复或导入项目" :
    ready ? "Enter 发送　Shift + Enter 换行" : "内网未就绪，可切换离线演示";
}

async function loadHealth() {
  state.health = await api("/health");
  setHostToken(state.health.host_token);
  $("#mode-select").value = state.health.default_mode;
  updateStatus();
}

function projectName(project) {
  return project.display_name || project.project_id;
}

const knowledgeSlots = [
  ["inspection", "检测"], ["distress_detail", "病害"], ["section", "路段"], ["structure", "结构"],
  ["traffic", "交通"], ["maintenance_history", "建养"], ["environment", "环境"],
];

async function refreshForecastModel() {
  const seq = ++state.forecastRevision;
  const projectId = state.projectId;
  const status = $("#forecast-model-status");
  const train = $("#forecast-model-train");
  state.forecastModel = null;
  train.hidden = true;
  if (!projectId) {
    status.textContent = "请先恢复或导入项目";
    return;
  }
  if (!$("#research-advanced").open) return;
  const version = $("#forecast-version").value;
  const triad = version === "v3_5", unified = version === "v3_6";
  status.textContent = unified ? "正在核对统一预测条件…" : triad ? "正在读取三引擎模型状态…" : "正在读取方案一模型状态…";
  try {
    const model = await api(`/projects/${encodeURIComponent(projectId)}/forecast_model${triad || unified ? "?forecast_version=" + version : ""}`);
    if (seq !== state.forecastRevision || projectId !== state.projectId) return;
    state.forecastModel = { ...model, triad, unified };
    const tier = model.data_maturity_tier.split("_")[0];
    const fallback = triad && model.recommended_short_term !== "gd_hybrid_f0_v3_5";
    const message = unified ? `次年 ${model.recommended_short_term} · 多年 ${model.recommended_long_term} · ${model.cached_ready ? "次年缓存就绪" : "按需计算"}` :
      fallback ? "样本不足，沿用 v3.4" : model.cached_ready ? "缓存就绪" :
      tier === "L1" ? "单年持平初筛" : "可在本地训练";
    const level = {L0:"内置演示路网", L1:"单年资料", L2:"双年实测", L3:"多年实测"}[tier] || "按项目年限匹配";
    status.textContent = `${level} · ${message}`;
    train.hidden = fallback || (unified ? !model.eligible_origin_units : tier === "L1") || !model.data_version;
  } catch {
    if (seq === state.forecastRevision) status.textContent = "暂时无法读取模型状态";
  }
}

async function trainForecastModel() {
  const model = state.forecastModel;
  if (!model) return;
  $("#forecast-model-status").textContent = model.unified ? "正在计算次年统一预测…" : model.triad ? "正在本地训练三引擎…" : "正在本地训练方案一模型…";
  try {
    const result = await api(`/projects/${encodeURIComponent(state.projectId)}/forecast_model/train`,
      { expected_version: model.data_version, ...(model.unified ? { forecast_version: "v3_6" } : model.triad ? { forecast_version: "v3_5" } : {}) });
    if (model.triad && result.forecast_release_version !== "v3_5") {
      feedback("样本不足，当前项目沿用 v3.4。");
      return;
    }
    feedback(result.cache_hit ? "已命中当前项目的模型缓存。" :
      model.unified ? "次年预测完成，已更新项目缓存。" : "本地训练完成，模型缓存已更新。");
  } finally {
    if (model.seed_backed && !model.has_overlay) await loadProjects();
    else await refreshForecastModel();
  }
}

export function conflictNotice(profile) {
  const note = make("p", `${profile.conflict_count} 项冲突待核对`, "coverage-conflicts");
  note.title = conflictLabels(profile.conflict_breakdown).join("、") || "暂无分类明细";
  note.setAttribute("aria-label", `${note.textContent}。${note.title}`);
  return note;
}

async function refreshKnowledgeProfile(projectId) {
  if (projectId !== state.projectId) return;
  const seq = ++state.profileRevision;
  const host = $("#knowledge-profile");
  if (!projectId) {
    host.replaceChildren();
    return;
  }
  const head = make("div", null, "coverage-head");
  head.append(make("strong", "JTG/T 5310-2026"), make("span", "读取中…"));
  host.replaceChildren(head);
  try {
    const engine = $("#forecast-version").value === "v3_6" ? "?forecast_version=v3_6" : "";
    const profile = await api(`/projects/${encodeURIComponent(projectId)}/knowledge_profile${engine}`);
    if (seq !== state.profileRevision) return;
    const project = state.projects.find((p) => p.project_id === projectId);
    if (profile.has_overlay && !project.has_overlay) {
      // The first save also binds project parameters. Refresh the active
      // session's version notice without silently switching conversations.
      await loadProjects(projectId);
      return;
    }
    project.has_overlay = profile.has_overlay;
    if (Number.isInteger(profile.management_section_count)) {
      project.route_code_count = profile.route_code_count;
      project.management_section_count = profile.management_section_count;
      project.route_sections = profile.route_sections;
      showProject();
    }
    const slots = make("div", null, "coverage-slots");
    let ready = 0;
    for (const [key, name] of knowledgeSlots) {
      const present = profile.readiness[key] === true;
      if (present) ready += 1;
      const slot = make("span", name, present ? "coverage-slot is-ready" : "coverage-slot");
      slot.title = `${name}资料${present ? "已具备" : "待补充"}`;
      slot.setAttribute("aria-label", slot.title);
      slots.append(slot);
    }
    head.replaceChildren(make("strong", "JTG/T 5310-2026"), make("span", `${ready}/7 类`));
    host.append(slots);
    if (profile.conflict_count > 0) {
      host.append(conflictNotice(profile));
    }
  } catch {
    if (seq === state.profileRevision) host.replaceChildren(make("span", "暂时无法读取资料覆盖情况"));
  }
}

function showProject() {
  const project = state.projects.find((p) => p.project_id === state.projectId);
  $("#welcome-project").hidden = !project;
  $("#welcome-empty").hidden = Boolean(project);
  $("#project-select").value = state.projectId || "";
  if (!project) {
    $("#project-badge").textContent = "暂无可用项目";
    $("#project-stats").replaceChildren();
    return;
  }
  $("#project-badge").textContent = projectName(project);
  const years = project.years || [];
  const stats = [
    ["检测年份", years.length > 1 ? `${years[0]}–${years.at(-1)}` : years[0]],
    ["路线编码数", project.route_code_count ?? project.route_ids?.length],
    ...(project.management_section_count ? [["管养分段", project.management_section_count]] : []),
    ["路段单元", project.unit_count?.toLocaleString("zh-CN")],
    ["数据状态", project.has_overlay ? "已叠加更新" : "已就绪"],
    ["项目参数", project.parameter_version ? "自定义参数" : "默认参数"],
  ];
  const list = make("dl");
  for (const [label, value] of stats) {
    const metric = make("div");
    metric.append(make("dt", label), make("dd", value ?? "待核"));
    list.append(metric);
  }
  const overview = $("#project-stats");
  overview.replaceChildren(make("strong", "项目概况"), list);
  if (project.route_sections?.length) {
    const routes = make("details", null, "project-route-names");
    routes.append(make("summary", "路线编码与管养分段"));
    for (const entry of project.route_sections) {
      routes.append(make("p", [...new Set([entry.route_code, entry.route_name])].join(" · ")));
    }
    overview.append(routes);
  }
}

function clearConversation() {
  $("#include-ancillary").checked = false;
  state.revision += 1;
  state.snapshot = null;
  state.panelId = null;
  showRunningDelegations([]);
  $("#feed").replaceChildren();
  $("#feed").hidden = true;
  $("#welcome").hidden = false;
  $("#workspace-tabs").replaceChildren();
  $("#workspace-body").replaceChildren();
  $("#workspace-subtitle").textContent = "";
  $("#panel-count").textContent = "0";
  $("#workspace-toggle").disabled = true;
  closeWorkspace();
  showQuickMenu(false);
}

async function loadProjects(preferredId = state.projectId, fresh = false) {
  const data = await api("/projects");
  state.projects = data.projects;
  state.trash = data.trash;
  const select = $("#project-select");
  select.replaceChildren(...state.projects.map((p) => new Option(projectName(p), p.project_id)));
  const target = state.projects.some((p) => p.project_id === preferredId) ? preferredId : state.projects[0]?.project_id ?? null;
  if (!target) select.append(new Option("暂无可用项目", ""));
  if (target !== state.projectId || fresh) {
    state.sessionId = null;
    input.value = "";
    clearConversation();
  }
  state.projectId = target;
  showProject();
  await loadSessions({ fresh });
  refreshKnowledgeProfile(target);
  refreshForecastModel();
}

function sessionOptions() {
  const select = $("#session-select");
  const options = state.sessions.map((s) => new Option(
    `${s.title} · ${s.mode === "offline" ? "离线" : "Qwen4"} · ${s.stack_profile === "research_v4" ? "研究 V4" : "标准"}`, s.session_id));
  if (!state.sessionId) options.unshift(new Option(state.projectId ? "新会话" : "暂无会话", ""));
  select.replaceChildren(...options);
  select.value = state.sessionId || "";
}

function showStack(profile = "research_v4") {
  $("#stack-profile").value = profile;
  $("#research-summary").hidden = profile !== "research_v4";
}

export function automaticSession(sessions, defaultMode) {
  return defaultMode === "offline" ? sessions.find((s) => s.mode === "offline") : sessions[0];
}

const defaultEngines = { forecast_version: "v3_4", decision_version: "v4_1" };

function showEngines(versions) {
  $("#forecast-version").value = versions.forecast_version ?? "";
  $("#decision-version").value = versions.decision_version ?? "";
  const fees = state.health?.ancillary_per_m2;
  $("#fee-choice").hidden = versions.decision_version !== "v4_1" || !fees;
  if (fees) $("#fee-choice-text").textContent = `本轮排程另计标线 ${fees.marking} 元/㎡、清扫 ${fees.cleaning} 元/㎡`;
}

async function loadSessions({ fresh = false } = {}) {
  state.sessions = state.projectId ? (await api(`/sessions?project_id=${encodeURIComponent(state.projectId)}`)).sessions : [];
  if (!state.sessions.some((s) => s.session_id === state.sessionId)) {
    const mode = state.health.default_mode;
    state.sessionId = fresh ? null : automaticSession(state.sessions, mode)?.session_id || null;
    if (!state.sessionId) $("#mode-select").value = mode;
  }
  sessionOptions();
  if (state.sessionId) await loadSnapshot();
  else {
    showStack("research_v4");
    showEngines(state.health.ui_defaults ?? defaultEngines);
    clearConversation();
  }
}

async function createSession(mode = $("#mode-select").value, defaults = false) {
  if (!state.projectId) return;
  const options = { project_id: state.projectId, mode, stack_profile: $("#stack-profile").value };
  const engines = state.health.ui_defaults ?? defaultEngines;
  options.forecast_version = (!defaults && $("#forecast-version").value) || engines.forecast_version;
  options.decision_version = (!defaults && $("#decision-version").value) || engines.decision_version;
  const session = await api("/sessions", options);
  clearConversation();
  state.sessionId = session.session_id;
  state.sessions.unshift(session);
  $("#mode-select").value = session.mode;
  showStack(session.stack_profile);
  showEngines(session);
  sessionOptions();
  const project = state.projects.find((p) => p.project_id === session.project_id);
  if (session.mode === "qwen" && project?.seed_backed && !project.has_overlay) {
    // The first interactive session binds editable parameters and a new model profile.
    await loadProjects(session.project_id);
  }
  if (narrow.matches) toggleSidebar(false);
  updateStatus();
}

function sessionPath(sid = state.sessionId) {
  return `/sessions/${encodeURIComponent(sid)}`;
}

async function loadSnapshot(turn) {
  const sid = state.sessionId;
  if (!sid) return;
  const revision = ++state.revision;
  const snapshot = await api(sessionPath(sid) + (turn ? `?turn=${turn}` : ""));
  if (revision !== state.revision || sid !== state.sessionId) return;
  applySnapshot(snapshot);
}

function applySnapshot(snapshot, { preserve = false, polling = false } = {}) {
  const old = state.snapshot;
  const previous = preserve ? selectedTurn(old)?.turn : null;
  const chosen = snapshot.turns.find((t) => t.turn === previous) || selectedTurn(snapshot);
  const wasOpen = shell.classList.contains("workspace-open");
  state.snapshot = snapshot;
  setBusy(state.busy);
  if (!state.chatInFlight) showRunningDelegations(snapshot.subagents);
  $("#mode-select").value = state.snapshot.session.mode;
  showStack(state.snapshot.session.stack_profile || "legacy");
  const decision = snapshot.state?.decision_version ?? snapshot.session.decision_version;
  const version = snapshot.state?.forecast_version ?? snapshot.session.forecast_version;
  showEngines({ forecast_version: version, decision_version: decision });
  if ((version === "v3_4" || version === "v3_5" || version === "v3_6") && !state.forecastModel?.cached_ready &&
      chosen?.panels.includes("forecast")) refreshForecastModel();
  updateStatus();
  if (!chosen) {
    renderFeed();
    closeWorkspace();
    return;
  }
  const keep = previous === chosen.turn && chosen.panels.includes(state.panelId);
  const focus = keep ? old.focusArtifactId : (chosen.active_panel_hint === "plan_compare" ?
    preferredPlan(turnArtifacts(chosen)) : null);
  selectTurn(chosen, focus);
  renderFeed(preserve);
  if (!chosen.panels.length) {
    closeWorkspace();
    return;
  }
  const panel = keep ? state.panelId : chosen.active_panel_hint || chosen.panels[0];
  const editing = $("#workspace-body").contains(document.activeElement) &&
    document.activeElement.matches("input, select, textarea");
  if (polling && keep && (panel !== "governance_ops" || editing)) {
    renderTabs();
  } else {
    selectPanel(panel, focus);
  }
  if (!preserve || wasOpen) openWorkspace();
}

function selectTurn(turn, artifactId) {
  Object.assign(state.snapshot, {
    selected_turn: turn.turn,
    panels: turn.panels,
    active_panel_hint: turn.active_panel_hint,
    focusArtifactId: artifactId,
  });
  const pending = state.snapshot.hitl_requests.filter(isPending).length;
  const count = turnArtifacts(turn).length;
  $("#panel-count").textContent = String(count + pending);
  $("#workspace-toggle").disabled = !turn.panels.length;
  $("#workspace-toggle").title = `本轮 ${count} 份成果，${pending} 项待确认`;
  for (const node of document.querySelectorAll("#feed .turn")) {
    node.classList.toggle("selected", Number(node.dataset.turn) === turn.turn);
  }
}

function focusTurn(number, artifactId = null, forcedPanel = null) {
  const turn = state.snapshot?.turns.find((t) => t.turn === number);
  if (!turn) return;
  state.revision += 1;
  selectTurn(turn, artifactId);
  const receipt = artifactId && turnArtifacts(turn).find((r) => r.artifact_id === artifactId);
  const panel = forcedPanel || receipt?.panel_id || turn.active_panel_hint || turn.panels[0];
  if (!panel || !turn.panels.includes(panel)) {
    closeWorkspace();
    return;
  }
  selectPanel(panel, artifactId);
  openWorkspace();
}

function isPending(request) {
  return request.status === "pending" && request.current !== false;
}

function renderPendingActions(bubble, turn) {
  const snapshot = state.snapshot;
  if (snapshot.read_only) return;
  const requests = snapshot.hitl_requests.filter((r) => isPending(r) && turn.request_ids.includes(r.request_id)
    && snapshot.turns.findLast(t => t.request_ids?.includes(r.request_id))?.turn === turn.turn);
  const linked = new Set(snapshot.hitl_requests.filter(isPending).map((r) => r.memory_event_id));
  const drafts = snapshot.memory.records.filter((r) => r.status === "proposed" &&
    r.source_session_id === state.sessionId && r.source_turn === turn.turn && !linked.has(r.event_id));
  for (const item of [...requests, ...drafts]) {
    const draft = !item.request_id;
    const note = draft ? item : snapshot.memory.records.find((r) => r.event_id === item.memory_event_id);
    const bar = make("div", null, "inline-governance");
    bar.append(make("strong", note ? (note.kind === "engineering_note" ? "确认工程备注" :
      "确认下次试算前提") : item.question));
    if (note) {
      bar.append(make("p", memoryDescription(note)));
      if (memoryGuidance(note)) bar.append(make("p", memoryGuidance(note), "muted"));
    }
    const actions = make("div", null, "action-row");
    const needsChoice = item.kind === "request_missing_inputs" || item.options?.length;
    for (const action of needsChoice ? ["reject"] : ["approve", "reject"]) {
      const label = action === "approve" ?
        (note ? note.kind === "engineering_note" ? "保留备注" : "确认试算条件" : "确认本项复核") : "驳回";
      actions.append(button(label, "action-button secondary", () => {
        const decide = draft ? viewApi.decideMemory : viewApi.decideHitl;
        exclusive(() => decide(item.request_id || item.event_id, { action, reviewer: "local_host" }));
      }));
    }
    actions.append(button(needsChoice ? "补充或选择" : "查看确认记录", "text-button",
      () => focusTurn(turn.turn, null, "governance_ops")));
    bar.append(actions);
    bubble.append(bar);
  }
}

function assistantCard() {
  const answer = make("div", null, "assistant bubble");
  const header = make("div", null, "answer-head");
  const avatar = make("span", null, "assistant-avatar");
  avatar.setAttribute("aria-hidden", "true");
  avatar.append(icon("road"));
  header.append(avatar, make("strong", "养护助手"));
  answer.append(header);
  return { answer, header };
}

function pendingTurn(text) {
  const progress = make("article", null, "turn pending-turn");
  const { answer, header } = assistantCard();
  const dots = make("span", null, "thinking-dots");
  dots.setAttribute("aria-hidden", "true");
  dots.append(make("i"), make("i"), make("i"));
  header.append(dots);
  const message = make("p", "正在核对项目与本轮问题…", "thinking-message");
  message.setAttribute("role", "status");
  answer.append(message);
  progress.append(make("div", text, "user bubble"), answer);
  progress.liveMessage = message;
  return progress;
}

function renderFeed(preserve = false) {
  const feed = $("#feed");
  const scroll = feed.scrollTop;
  const turns = state.snapshot?.turns || [];
  $("#welcome").hidden = turns.length > 0;
  feed.hidden = !turns.length;
  feed.replaceChildren();
  for (const turn of turns) {
    const item = make("article", null, "turn");
    item.dataset.turn = turn.turn;
    item.classList.toggle("selected", turn.turn === state.snapshot.selected_turn);
    item.addEventListener("click", (event) => {
      if (event.target.closest("button, input, a, select, summary") || window.getSelection()?.toString()) return;
      focusTurn(turn.turn);
    });
    const user = make("div", turn.user_text, "user bubble");
    const { answer, header } = assistantCard();
    const status = { complete: "已完成", partial: "部分交付", incomplete:
      turnArtifacts(turn).length ? "已有成果 · 文字未完成" : "未完成" };
    const focus = button(`第 ${turn.turn} 轮 · ${status[turn.delivery_status] || turn.delivery_status}`,
      "text-button turn-status", () => focusTurn(turn.turn));
    focus.dataset.status = turn.delivery_status || "";
    header.append(focus);
    const content = make("div", null, "answer-text");
    content.append(renderMarkdown(turn.answer || "这次没有生成完整答复，请缩小查询范围后重试。"));
    answer.append(content);
    const chips = make("div", null, "artifact-chips");
    for (const r of turnArtifacts(turn)) {
      const label = [artifactTitle(r), sourceLabel(turn, r)].filter(Boolean).join(" · ");
      const chip = button(label, "artifact-chip", () => focusTurn(turn.turn, r.artifact_id));
      const hint = /[\u4e00-\u9fff]/.test(r.summary || "") && !/[{}]|[a-z]+_[a-z]+/i.test(r.summary)
        ? r.summary : label;
      chip.title = `${hint} · ${r.artifact_id}`;
      chip.dataset.artifactId = r.artifact_id;
      chip.setAttribute("aria-pressed", String(turn.turn === state.snapshot.selected_turn &&
        r.artifact_id === state.snapshot.focusArtifactId));
      chip.prepend(icon("stack"));
      chips.append(chip);
    }
    if (chips.childElementCount) answer.append(chips);
    offerRecovery(answer, turn);
    renderPendingActions(answer, turn);
    item.append(user, answer);
    feed.append(item);
  }
  feed.scrollTop = preserve ? scroll : feed.scrollHeight;
}

function syncPanels() {
  const side = narrow.matches ? shell.classList.contains("sidebar-open") : !shell.classList.contains("sidebar-collapsed");
  const pane = shell.classList.contains("workspace-open");
  $("#sidebar").inert = !side;
  $("#sidebar-toggle").setAttribute("aria-expanded", String(side));
  $("#workspace-pane").inert = !pane;
  $("#workspace-pane").setAttribute("aria-hidden", String(!pane));
  $("#workspace-toggle").setAttribute("aria-expanded", String(pane));
  $("#scrim").hidden = !narrow.matches || !(side || pane);
  $("#dialogue").inert = narrow.matches && (side || pane);
}

function toggleSidebar(open) {
  if (narrow.matches) {
    shell.classList.toggle("sidebar-open", open);
    if (open) shell.classList.remove("workspace-open");
  } else {
    shell.classList.toggle("sidebar-collapsed", !open);
  }
  syncPanels();
}

function openWorkspace() {
  if (!state.snapshot?.panels.length) return;
  shell.classList.remove("sidebar-open");
  shell.classList.add("workspace-open");
  syncPanels();
}

function closeWorkspace() {
  shell.classList.remove("workspace-open");
  syncPanels();
}

function renderTabs() {
  const tabs = $("#workspace-tabs");
  tabs.replaceChildren();
  for (const panel of state.snapshot.panels) {
    const tab = button(panelLabels[panel], "workspace-tab", () => selectPanel(panel));
    tab.classList.toggle("active", panel === state.panelId);
    tab.setAttribute("aria-pressed", String(panel === state.panelId));
    tab.dataset.panelId = panel;
    tabs.append(tab);
  }
  $("#workspace-subtitle").textContent = `第 ${state.snapshot.selected_turn} 轮`;
}

function selectPanel(panelId, artifactId = null) {
  if (!state.snapshot?.panels.includes(panelId)) return;
  state.panelId = panelId;
  if (!artifactId && panelId === "plan_compare") artifactId = preferredPlan(turnArtifacts(selectedTurn(state.snapshot)));
  state.snapshot.focusArtifactId = artifactId;
  renderTabs();
  renderPanel($("#workspace-body"), panelId, state.snapshot, viewApi);
  for (const chip of document.querySelectorAll("#feed [data-artifact-id]")) {
    chip.setAttribute("aria-pressed", String(artifactId === chip.dataset.artifactId && Boolean(chip.closest(".turn.selected"))));
  }
}

async function govern(path, body = {}) {
  const sid = state.sessionId;
  state.revision += 1;
  const result = await api(sessionPath(sid) + path, body);
  if (sid !== state.sessionId) return;
  state.revision += 1;
  applySnapshot(result.session, { preserve: true });
  const id = path.match(/^\/(?:hitl|memory)\/([^/]+)\/decide$/)?.[1];
  const linked = result.session.hitl_requests.find(r => r.request_id === id)?.memory_event_id;
  const item = result.session.memory.records.find(r => r.event_id === (linked || id));
  feedback(body.action === "approve" && item ? `本地记录已更新。${memoryGuidance(item)}` : "本地记录已更新。");
}

function traceCell(artifactId, rowIndex) {
  return api(`${sessionPath()}/artifacts/${encodeURIComponent(artifactId)}/trace_cell`, { row_index: rowIndex });
}

async function editProjectParameters(proposal = null) {
  const pid = state.projectId;
  await openParametersDialog($("#drawer"), pid, (saved) => exclusive(async () => {
    if (pid !== state.projectId) return;
    await loadProjects(pid, true);
    const version = saved?.parameter_version ? " · " + saved.parameter_version.slice(0, 8) : "";
    feedback(`项目参数已生效${version}。新会话按本版试排，原会话保留历史结果。`);
  }), proposal);
}

const viewApi = {
  prepareParameter: async (event) => {
    const session = state.sessionId;
    try {
      const preview = await api(`${sessionPath(session)}/memory/${encodeURIComponent(event)}/parameter_preview`);
      if (session === state.sessionId) await editProjectParameters(preview);
    } catch (error) { report(error); }
  },
  revision: (path, body) => api(path, body),
  referencePrices: aid => api(`${sessionPath()}/artifacts/${encodeURIComponent(aid)}/reference_prices`),
  libraries: async (pid, body) => {
    const result = await api(`/projects/${encodeURIComponent(pid)}/libraries${body ? "/save_from_artifact" : ""}`, body);
    if (body && pid === state.projectId && result.library_id) {
      await refreshKnowledgeProfile(pid);
      if (pid === state.projectId) feedback(`已保存项目库版本 ${result.library_id}，可从已存版本导出。`);
    }
    return result;
  },
  trace: traceCell,
  artifactPage: (aid, params) => api(`${sessionPath()}/artifacts/${encodeURIComponent(aid)}?${new URLSearchParams(params)}`),
  templateView: (aid, params) => api(`${sessionPath()}/artifacts/${encodeURIComponent(aid)}/template_view?${new URLSearchParams(params)}`),
  openArtifact: (turn, aid) => focusTurn(turn, aid),
  decideHitl: (id, body) => govern(`/hitl/${encodeURIComponent(id)}/decide`, body),
  decideMemory: (id, body) => govern(`/memory/${encodeURIComponent(id)}/decide`, body),
  rollbackMemory: (knowledge_version) => govern("/memory/rollback", { knowledge_version }),
  cancelJob: (id) => govern(`/jobs/${encodeURIComponent(id)}/cancel`),
  cancelSubagent: (id) => govern(`/subagents/${encodeURIComponent(id)}/cancel`),
};

export async function traceBlob(sid) {
  const response = await fetch(`/api/v6${sessionPath(sid)}/export_trace`);
  if (!response.ok) throw new Error("轨迹导出失败，请检查本地会话记录。");
  // Re-encoding in JavaScript changes numeric spellings such as 90.0 and breaks trace verification.
  return await response.blob();
}

async function exportTrace() {
  const sid = state.sessionId;
  const url = URL.createObjectURL(await traceBlob(sid));
  const link = make("a");
  link.href = url;
  link.download = `agent_v6_trace_${sid}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}


function offerRecovery(answer, turn) {
  if (turn.delivery_status !== "incomplete" || state.snapshot?.read_only) return;
  const retry = turn.user_text && turn.user_text !== "本轮输入未保存";
  const controls = make("div", null, "action-row recovery-controls");
  if (retry) controls.append(button("修改本问", "text-button", () => {
    if (state.busy) return;
    input.value = turn.user_text;
    input.focus();
  }), button("重试本问", "text-button", () => submitMessage(turn.user_text)));
  controls.append(button("用最新参数续接", "text-button", () =>
    resumeSession(input.value || (retry ? turn.user_text : ""))));
  answer.append(controls);
}

function resumeSession(draft = "") {
  return exclusive(async () => {
    const label = state.snapshot?.session?.title;
    await createSession($("#mode-select").value, true);
    input.value = draft;
    feedback(`已用最新参数续接${label ? "「" + label + "」" : ""}。原会话保留，可在项目库版本中对照。${draft ? "请核对下方草稿后发送。" : ""}`);
    input.focus();
  });
}

function renameSession() {
  if (!state.sessionId || state.busy) return;
  const sid = state.sessionId;
  const dialog = $("#drawer");
  const box = dialogContent(dialog, "重命名会话", "标题仅用于本地检索，已保存的方案和会话记录保持原样。");
  const form = make("form", null, "dialog-form");
  const field = make("label", "会话标题", "field");
  const title = make("input");
  title.value = state.sessions.find(s => s.session_id === sid)?.title || "";
  title.maxLength = 60;
  title.required = true;
  title.setAttribute("aria-label", "会话标题");
  field.append(title);
  const save = make("button", "保存标题", "action-button");
  save.type = "submit";
  const message = make("div", null, "form-error");
  message.setAttribute("role", "alert");
  form.append(field, message, save);
  form.addEventListener("submit", async e => {
    e.preventDefault();
    if (save.disabled || sid !== state.sessionId) return;
    save.disabled = true;
    try {
      const row = await api(sessionPath(sid) + "/rename", {title: title.value.trim()});
      state.sessions = state.sessions.map(s => s.session_id === sid ? row : s);
      if (state.snapshot?.session.session_id === sid) state.snapshot.session = row;
      sessionOptions();
      dialog.close();
    } catch (error) {
      message.textContent = error.message;
      save.disabled = false;
    }
  });
  box.append(form);
  title.focus();
}

function watchTurn(progress, sid) {
  const pane = $("#workspace-pane");
  const label = $("#updating-notice");
  const message = progress.liveMessage;
  const stop = button("停止本轮", "text-button", async () => {
    if (!run || stop.disabled) return;
    stop.disabled = true;
    try {
      await api(sessionPath(sid) + "/cancel", {run_id:run});
      if (message) message.textContent = "已请求停止，当前计算步骤返回后结束。";
    } catch (error) {
      if (!ended) feedback(error.message, true);
      stop.disabled = false;
    }
  });
  let ended = false, querying = false, run = null;
  const started = Date.now();
  stop.disabled = true;
  progress.append(stop);
  pane.classList.add("is-updating");
  $("#workspace-body").inert = true;
  label.hidden = false;
  const tick = async () => {
    if (querying || ended || state.sessionId !== sid) return;
    querying = true;
    try {
      const result = await api(sessionPath(sid) + "/progress");
      if (ended || !message || !result.active || sid !== state.sessionId) return;
      if (!run) run = result.run_id;
      if (result.run_id !== run) return;
      stop.disabled = result.cancel_requested;
      const parts = [result.cancel_requested ? "已请求停止，等待当前步骤结束" : result.phase];
      if (result.start_year) parts.push(result.start_year === result.end_year ? `${result.start_year} 年` :
        `${result.start_year}–${result.end_year} 年`);
      if (result.unit_count != null) parts.push(`${result.unit_count.toLocaleString()} 个评定单元`);
      if (result.total > 0 && result.completed != null) parts.push(`${Math.floor(result.completed / result.total * 100)}%`);
      if (result.returned_rows) parts.push(`已返回 ${result.returned_rows.toLocaleString()} 行`);
      parts.push(`已用 ${result.elapsed_seconds} 秒`);
      message.textContent = parts.join(" · ");
    } catch {
      if (!ended && message) message.textContent = `仍在等待本轮结果 · 已用 ${Math.floor((Date.now()-started)/1000)} 秒`;
    } finally {
      querying = false;
    }
  };
  const timer = setInterval(tick, 1500);
  return () => {
    ended = true;
    clearInterval(timer);
    pane.classList.remove("is-updating");
    $("#workspace-body").inert = false;
    label.hidden = true;
  };
}


function submitMessage(message) {
  const text = message.trim();
  if (!text || !state.projectId || state.busy || state.snapshot?.read_only) return;
  showQuickMenu(false);
  if (baselineQuestion(text)) {
    openBaselineCheck($("#drawer"), state.projectId, text).catch(report);
    return;
  }
  exclusive(async () => {
    const includeFees = !$("#fee-choice").hidden && $("#include-ancillary").checked;
    if (!state.sessionId) await createSession();
    state.revision += 1;
    const feed = $("#feed");
    const progress = pendingTurn(text);
    $("#welcome").hidden = true;
    feed.hidden = false;
    feed.append(progress);
    feed.scrollTop = feed.scrollHeight;
    input.value = "";
    state.chatInFlight = true;
    const finish = watchTurn(progress, state.sessionId);
    try {
      const body = { message: text, mode: $("#mode-select").value };
      if (body.mode === "offline") body.allow_local_review = true;
      if (includeFees) body.include_ancillary_cost = true;
      const result = await api(sessionPath() + "/chat", body);
      if (result.local_review) {
        progress.remove();
        if (!input.value) input.value = text;
        if (!state.snapshot?.turns.length) {
          feed.hidden = true;
          $("#welcome").hidden = false;
        }
        const review = result.local_review;
        if (review.kind === "library_selection") {
          showLibraries(review.detail);
        } else if (review.kind === "budget_means") {
          const turn = selectedTurn(state.snapshot);
          const panel = dialogContent($("#drawer"), "核对预算档位与平均 PQI",
            (turn ? "当前选中第 " + turn.turn + " 轮。" : "") + "只读核对，不生成新方案。问题已保留。");
          renderBudgetReview(panel, state.snapshot, review);
        }
        return;
      }
      $("#include-ancillary").checked = includeFees && result.turn?.delivery_status === "incomplete";
      const session = result.session.session;
      state.sessions = [session, ...state.sessions.filter((s) => s.session_id !== session.session_id)];
      sessionOptions();
      applySnapshot(result.session);
      if (result.turn?.delivery_status === "incomplete" && !input.value) {
        input.value = text;
        feedback("本轮未完成，问题已保留在编辑框。请核对后重试或用最新参数续接。");
      }
    } catch (error) {
      progress.remove();
      $("#include-ancillary").checked = includeFees;
      if (!input.value) input.value = text;
      if (error.status === 409) await loadSnapshot();
      else if (!state.snapshot?.turns.length) clearConversation();
      throw error;
    } finally {
      finish();
      state.chatInFlight = false;
      state.revision += 1;
      showRunningDelegations([]);
    }
  });
}

let quickIndex = 0;
let matches = [];
function showQuickMenu(open, term = "") {
  const menu = $("#quick-menu");
  menu.hidden = !open;
  $("#quick-toggle").setAttribute("aria-expanded", String(open));
  if (!open) return;
  quickIndex = 0;
  matches = tasks.filter(([, name, prompt]) => (name + prompt).toLowerCase().includes(term.trim().toLowerCase()));
  const list = $("#quick-list");
  list.replaceChildren();
  for (const [symbol, name, prompt] of matches) {
    const item = button("", "quick-item", () => submitMessage(prompt));
    item.setAttribute("role", "option");
    item.append(icon(symbol), make("strong", name), make("small", prompt));
    list.append(item);
  }
  if (!matches.length) list.append(make("p", "没有匹配任务，请调整关键词。", "muted"));
  highlightTask();
}

function highlightTask() {
  const items = document.querySelectorAll(".quick-item");
  items.forEach((node, i) => node.setAttribute("aria-selected", String(i === quickIndex)));
  items[quickIndex]?.scrollIntoView({ block: "nearest" });
}

function setupQuickTasks() {
  for (const [symbol, name, prompt] of tasks) {
    const task = button("", "starter", () => submitMessage(prompt));
    const iconWell = make("span", null, "starter-icon");
    iconWell.setAttribute("aria-hidden", "true");
    iconWell.append(icon(symbol));
    const copy = make("span", null, "starter-copy");
    copy.append(make("strong", name), make("small", prompt));
    task.append(iconWell, copy, icon("arrow"));
    task.title = prompt;
    $("#starters").append(task);
  }
  $("#quick-toggle").addEventListener("click", () => {
    showQuickMenu($("#quick-menu").hidden);
    input.focus();
  });
  input.addEventListener("input", () => showQuickMenu(input.value.startsWith("/"), input.value.slice(1)));
  input.addEventListener("keydown", (event) => {
    if (event.isComposing || event.keyCode === 229) return;
    if (!$("#quick-menu").hidden && ["ArrowUp", "ArrowDown", "Enter", "Escape"].includes(event.key)) {
      event.preventDefault();
      if (event.key === "Escape") {
        showQuickMenu(false);
        if (input.value === "/") input.value = "";
      } else if (matches.length) {
        if (event.key === "Enter") submitMessage(matches[quickIndex][2]);
        else {
          quickIndex = (quickIndex + (event.key === "ArrowUp" ? -1 : 1) + matches.length) % matches.length;
          highlightTask();
        }
      }
      return;
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      $("#composer").requestSubmit();
    }
  });
  document.addEventListener("click", (event) => {
    if (!event.target.closest("#composer")) showQuickMenu(false);
  });
}

function setupEvents() {
  $("#composer").addEventListener("submit", (event) => {
    event.preventDefault();
    submitMessage(input.value);
  });
  $("#workspace-toggle").addEventListener("click", () => {
    if (shell.classList.contains("workspace-open")) closeWorkspace();
    else openWorkspace();
  });
  $("#workspace-close").addEventListener("click", closeWorkspace);
  $("#trace-export").addEventListener("click", () => exportTrace().catch(report));
  $("#sidebar-toggle").addEventListener("click", () => toggleSidebar($("#sidebar").inert));
  $("#sidebar-close").addEventListener("click", () => toggleSidebar(false));
  function dismiss() {
    if (narrow.matches) toggleSidebar(false);
    closeWorkspace();
  }
  $("#scrim").addEventListener("click", dismiss);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented && !document.querySelector("dialog[open]")) dismiss();
  });
  narrow.addEventListener("change", () => {
    shell.classList.remove("sidebar-open");
    syncPanels();
  });
  $("#project-select").addEventListener("change", (e) => exclusive(() => loadProjects(e.target.value)));
  $("#session-select").addEventListener("change", (e) => exclusive(async () => {
    state.sessionId = e.target.value || null;
    clearConversation();
    input.value = "";
    if (narrow.matches) toggleSidebar(false);
    const row = state.sessions.find((s) => s.session_id === state.sessionId);
    if (row) $("#mode-select").value = row.mode;
    await loadSnapshot();
    await refreshForecastModel();
  }));
  const newSession = () => exclusive(async () => {
    await createSession($("#mode-select").value, true);
    input.value = "";
    input.focus();
  });
  $("#new-session").addEventListener("click", newSession);
  $("#history-new").addEventListener("click", () => {
    const previous = state.snapshot?.turns?.at(-1)?.user_text;
    return resumeSession(input.value || (previous && previous !== "本轮输入未保存" ? previous : ""));
  });
  $("#history-compare").addEventListener("click", showLibraries);
  $("#project-baselines").addEventListener("click", () =>
    openBaselineCheck($("#drawer"), state.projectId).catch(report));
  $("#rename-session").addEventListener("click", renameSession);
  const changeVersion = () => exclusive(async () => {
    const previous = state.sessions.find((s) => s.session_id === state.sessionId);
    try {
      await createSession();
      await refreshForecastModel();
    } catch (error) {
      showStack(previous?.stack_profile);
      showEngines(previous ?? state.health.ui_defaults ?? defaultEngines);
      throw error;
    }
  });
  $("#stack-profile").addEventListener("change", changeVersion);
  $("#forecast-version").addEventListener("change", changeVersion);
  $("#decision-version").addEventListener("change", changeVersion);
  $("#research-advanced").addEventListener("toggle", refreshForecastModel);
  $("#forecast-model-train").addEventListener("click", () => exclusive(trainForecastModel));
  $("#research-close").addEventListener("click", () => $("#research-dialog").close());
  $("#research-summary").addEventListener("click", () => exclusive(async () => {
    const summary = await api("/research_stack/summary");
    renderResearchSummary($("#research-content"), summary);
    $("#research-dialog").showModal();
  }));
  $("#mode-select").addEventListener("change", (e) => exclusive(async () => {
    try {
      await createSession(e.target.value);
    } catch (error) {
      $("#mode-select").value = state.snapshot?.session.mode || state.health.default_mode;
      throw error;
    }
  }));
  $("#import-project").addEventListener("click", () =>
    openBatchImportDialog($("#onboard"), (id) => exclusive(() => loadProjects(id, true))));
  $("#manage-project").addEventListener("click", () =>
    openManageDialog($("#drawer"), [...state.projects, ...state.trash], () => exclusive(() => loadProjects())));
  $("#project-libraries").addEventListener("click", showLibraries);
  $("#project-parameters").addEventListener("click", () => editProjectParameters().catch(report));
  $("#project-materials").addEventListener("click", () =>
    openMaterialsDialog($("#drawer"), state.projectId, refreshKnowledgeProfile,
      $("#mode-select").value === "qwen" && state.health.default_mode === "qwen").catch(report));
  $("#project-tables").addEventListener("click", () =>
    openTablesDialog($("#drawer"), state.projectId,
      () => exclusive(() => loadProjects(state.projectId, true)), refreshKnowledgeProfile).catch(report));
}

function showLibraries(guidance = null) {
  const name = state.projects.find(p => p.project_id === state.projectId)?.display_name || "当前项目";
  const panel = dialogContent($("#drawer"), "项目库版本与续编", name + " · 选择已存方案可导出、对照或另存调整稿。");
  if (typeof guidance === "string") panel.append(make("p", guidance, "notice"));
  const list = make("div", null, "library-actions");
  panel.append(list);
  renderLibraryHistory(list, state.projectId, viewApi)();
}

function showRunningDelegations(runs) {
  const host = $("#live-delegations");
  const active = runs.filter((run) => run.status === "running");
  host.hidden = !active.length;
  host.replaceChildren();
  const roles = { evidence_auditor: "证据核查", normative_case_analyst: "规范与案例分析", delivery_reviewer: "交付审校" };
  for (const run of active) {
    const row = make("div", null, "action-row");
    const sid = state.sessionId;
    const cancel = button("取消委托", "text-button", async () => {
      cancel.disabled = true;
      try {
        const result = await api(`${sessionPath(sid)}/subagents/${encodeURIComponent(run.subagent_id)}/cancel`, {});
        if (sid !== state.sessionId) return;
        if (state.chatInFlight) showRunningDelegations(result.session.subagents);
        else if (state.snapshot?.subagents.some((r) => r.subagent_id === run.subagent_id && r.status === "running")) {
          applySnapshot(result.session, { preserve: true });
        }
      } catch (error) {
        cancel.disabled = false;
        report(error);
      }
    });
    cancel.disabled = Boolean(run.cancel_requested);
    row.append(make("span", `${roles[run.role] || run.role} · ${cancel.disabled ? "正在取消" : "运行中"}`), cancel);
    host.append(row);
  }
}

async function pollJobs() {
  const inFlight = state.chatInFlight;
  if (state.polling || document.hidden || !state.sessionId) return;
  const hasDelegate = state.snapshot?.subagents.some((run) => run.status === "running");
  const hasJob = state.snapshot?.jobs.some((job) => ["queued", "running"].includes(job.status));
  if (!inFlight && (state.busy || !(hasDelegate || hasJob))) return;
  const sid = state.sessionId;
  const revision = state.revision;
  state.polling = true;
  try {
    const turn = state.snapshot?.selected_turn;
    const snapshot = await api(sessionPath(sid) + (turn && !inFlight ? `?turn=${turn}` : ""));
    if (revision !== state.revision || sid !== state.sessionId || inFlight !== state.chatInFlight) return;
    if (inFlight) {
      showRunningDelegations(snapshot.subagents);
      return;
    }
    if (state.busy) return;
    if (hasDelegate || JSON.stringify(snapshot.jobs) !== JSON.stringify(state.snapshot.jobs)) {
      applySnapshot(snapshot, { preserve: true, polling: true });
    }
  } catch (error) {
    report(error);
  } finally {
    state.polling = false;
  }
}

if (typeof document !== "undefined") {
  narrow = window.matchMedia("(max-width: 1119px)");
  shell = $(".shell");
  input = $("#message-input");
  setupEvents();
  setupQuickTasks();
  clearConversation();
  await exclusive(async () => {
    await loadHealth();
    await loadProjects();
  });
  setInterval(pollJobs, 1500);
}
