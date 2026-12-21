"use strict";
const $ = id => document.getElementById(id);
const isCompact = matchMedia("(max-width: 1100px)");
const isMobile = matchMedia("(max-width: 850px)");
const tabs = {steps: "工作步骤", evidence: "依据", artifacts: "成果"};
const logo = `<svg aria-hidden="true" class="logo" viewBox="0 0 36 36">
  <rect width="36" height="36" rx="10" fill="#0B7261"/>
  <path d="M5 28 14.5 9h4L13 28zM23 28 19 9h2.5L31 28z" fill="white"/>
  <path d="M17.3 28l.7-5m.3-3 .4-4m.15-2 .15-3" opacity=".9" stroke="white" stroke-width="1.5"/>
</svg>`;
const escapeHTML = x => String(x ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
function icon(name, size = 16) {
  if (!shapes[name]) throw new Error("Missing icon " + name);
  return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" class="icon"
    fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"
    stroke-linejoin="round">${shapes[name]}</svg>`;
}
function btn(action, label, cls = "btn", value = "", extra = "") {
  return `<button type="button" class="${cls}" data-action="${action}" data-value="${escapeHTML(value)}" ${extra}>${label}</button>`;
}
function toolButton(action, glyph, label, cls = "tool", value = "") {
  return btn(action, icon(glyph, 18), cls, value, `aria-label="${label}" title="${label}"`);
}
const announce = text => { $("announcer").textContent = text; };
const pressed = active => `aria-pressed="${!!active}"`;
const closeButton = () => toolButton("close", "X", "关闭");
let modalOpener, modalParent;
function rememberList() {
  const d = $("modal");
  if (!d.open) return;
  modalParent = {title:$("modal-title").textContent, html:d.querySelector(".modal-body").innerHTML,
    wide:d.classList.contains("wide"), y:d.querySelector(".modal-body").scrollTop,
    x:d.querySelector(".scroll-table")?.scrollLeft || 0, opener:document.activeElement};
}
function returnToList() {
  if (!modalParent) return;
  const {title,html,wide,y,x,opener} = modalParent;
  modalParent = null;
  openModal(title,html,wide);
  $("modal").querySelector(".modal-body").scrollTop = y;
  const table = $("modal").querySelector(".scroll-table");
  if (table) table.scrollLeft = x;
  focusEquivalent(opener);
}
function openModal(title, html, wide = false) {
  const dialog = $("modal");
  if (!dialog.open) modalOpener = document.activeElement;
  dialog.className = wide ? "wide" : "";
  dialog.innerHTML = `<header><div><span class="eyebrow">S01 · 合成示例</span>
    <h2 id="modal-title">${title}</h2></div>${closeButton()}</header><div class="modal-body">${html}</div>`;
  if (!dialog.open) dialog.showModal();
  dialog.querySelector(".modal-body").scrollTop = 0;
  dialog.querySelector("[data-action=close]").focus({preventScroll:true});
}
function closeModal() {
  if ($("modal").open) $("modal").close();
}
function findEquivalent(el) {
  const target = el?.closest("[data-action], [data-change], [id]");
  if (!target || target === document.body) return;
  if (target.isConnected) return target;
  if (target.id && $(target.id)) return $(target.id);
  const root = $("modal").open ? $("modal") : $("drawer").open ? $("drawer") : $("shell");
  return Array.from(root.querySelectorAll("[data-action],[data-change]")).find(other =>
    other.dataset.action === target.dataset.action && other.dataset.value === target.dataset.value &&
    other.dataset.change === target.dataset.change && (!other.dataset.change || other.value === target.value)
    && other.getClientRects().length);
}
function focusEquivalent(el) {
  const target = findEquivalent(el);
  if (target && target.getClientRects().length) target.focus({preventScroll:true});
}
$("modal").addEventListener("close", () => {
  if ($("modal").open) return;
  modalParent = null;
  $("modal").replaceChildren();
  focusEquivalent(modalOpener);
});
function navigation(inDrawer = false) {
  const isForecast = state.scene === "forecast";
  return `<div class="brand">${logo}<span>养护工作台</span>${inDrawer ? closeButton() : ""}</div>
    <div class="rail-content">
      <div class="project">${icon("FolderOpen",18)}<div><b>青岚高速西段</b><small>沥青路面 · 示例项目</small></div></div>
      <div class="rail-group"><h3>工作场景</h3>
      ${Object.entries(scenarios).map(([key,[title,glyph]])=>
        btn("scene",icon(glyph,17)+title,"nav-btn",key,pressed(state.scene === key))).join("")}</div>
      <div class="rail-group"><h3>预测记录</h3>
      ${Object.entries(records).map(([key,r])=>btn("record",
        `<span class="marker ${key}"></span>${r.label}<small>${r.short}</small>`, "nav-btn record",key,
        pressed(isForecast && state.record === key && !state.history))).join("")}
      ${btn("history",icon("History",16)+"五轮对话回放","nav-btn history","",pressed(isForecast && state.history))}</div>
    </div>
    <div class="rail-foot">
      ${btn("guide",icon("CircleHelp",17)+"评审说明","nav-btn")}
      <div class="local">${icon("FlaskConical",14)} S01 · 仅使用合成资料</div>
    </div>`;
}
function topBar() {
  return `<div class="title-group">
    ${toolButton("nav","PanelLeft","项目与示例","tool mobile-nav")}
    <h1>${scenarios[state.scene][0]}</h1><span class="example">示例</span>
    </div><div class="top-actions">
    ${state.scene === "forecast" ? btn("history",icon("History",15)+"回放","btn quiet replay") : ""}
    ${btn("details",icon("PanelRight",18)+'<span>本轮步骤</span>',"tool detail-toggle","",
      `aria-label="${isMobile.matches ? "打开本轮步骤" : state.right ? "收起本轮详情" : "展开本轮详情"}"`)}
    </div>`;
}
function fileLink(item) {
  return btn(item.action,
    `<span class="file-icon">${icon(item.icon || "FileText", 17)}</span><span>${item.title}<small>${item.note}</small></span>${icon("ChevronRight",15)}`,
    "file-link",item.value || "");
}
function timeline(steps) {
  return `<ol class="timeline">${steps.map(s=>`<li class="${s.kind || "done"}">
    <details><summary><i>${icon(s.kind === "warn" ? "CircleAlert" : s.kind === "idle" ? "CircleDashed" : "Check",s.kind === "done" ? 13 : 17)}</i>
    <span>${s.title}<small>${s.note}</small></span>${icon("ChevronDown",14)}</summary>
    <div class="step-detail">${s.detail}</div></details></li>`).join("")}</ol>`;
}
function inspector(scene, inDrawer = false) {
  const isLocked = state.scene === "forecast" && state.history;
  const historical = isLocked || scene.status === "只读回看";
  const count = scene.artifacts.length;
  const content = state.tab === "steps"
    ? timeline(scene.steps) + (count ? `<h3 class="asset-title">本轮成果</h3>${scene.artifacts.slice(0,2).map(fileLink).join("")}` : "")
    : `<div class="resource-list">${scene[state.tab].map(fileLink).join("") ||
       '<p class="muted small">这一步没有生成可查看的成果。</p>'}</div>`;
  return `<div class="detail-head"><span>${historical ? icon("LockKeyhole",16)+"历史回看" : "本轮详情"}</span>
    <span class="round">${scene.turn} · ${scene.version}</span>${inDrawer ? closeButton() : ""}</div>
    <div class="detail-tabs" role="group" aria-label="详情视图">${Object.entries(tabs).map(([k,t])=>
      btn("tab",t,"tab",k,pressed(k===state.tab))).join("")}</div>
    <div class="detail-body"><div class="summary-line"><span>${scene.status}</span><small>示例记录</small></div>
    ${content}${isLocked ? btn("current",icon("ArrowLeft",14)+"返回当前轮次","btn return") : ""}</div>`;
}
function render({top = false} = {}) {
  const previous = document.activeElement;
  const scene = ({import:importScene, forecast:forecastScene, budget:budgetScene})[state.scene]();
  const scroll = $("scroll");
  const scrollTop = top ? 0 : scroll.scrollTop;
  $("shell").classList.toggle("collapsed",!state.right);
  $("rail").innerHTML = navigation();
  $("top").innerHTML = topBar();
  $("thread").innerHTML = `${scene.before || ""}
    <div class="user-row"><div class="bubble">${scene.question}</div></div>
    <section class="response" aria-label="养护助手回复">
      <div class="assistant">${logo}<b>${state.scene === "forecast" && state.history ? "预期答复" : "养护助手"}</b><span>${scene.version} · ${scene.turn}</span></div>
      <div class="answer">${scene.answer}</div>${scene.body}
    </section>`;
  $("composer").innerHTML = scene.footer;
  $("inspector").innerHTML = inspector(scene);
  if (state.drawer) $("drawer").innerHTML = state.drawer === "rail" ? navigation(true) : inspector(scene,true);
  scroll.scrollTop = scrollTop;
  if (state.scene === "forecast") drawChart();
  focusEquivalent(previous);
  announce(`${scenarios[state.scene][0]}，${scene.turn}，${scene.status}`);
}
function guide() {
  openModal("评审说明",`<div class="guide">
    <p>这是沥青路面养护人员使用的交互样机。三个独立示例只在本页变化，刷新即恢复。不会读取本机表格、请求模型或写入项目。</p>
    <h3>三条验收路径</h3>
    ${[
      ["import","多表导入复核","核对三份表的字段，点开冲突原行，在确认前取消。"],
      ["forecast","五年衰减预测","切换三种记录，追问“所有路段”，再回看每一轮的步骤。"],
      ["budget","年度预算比选","把 15.5 万调到 9 万，比较项目进退，回看原版再返回。"]
    ].map(([key,title,note])=>fileLink({title,note,icon:scenarios[key][1],action:"scene",value:key})).join("")}
    <h3>六类预期成果</h3>
    <p class="muted small">以下是后续开发安排。本阶段仅评审操作方式。</p>
    <div class="guide-results">${results.map(([n,s,d])=>`<div><b>${n}</b><em>${s}</em><small>${d}</small></div>`).join("")}</div>
    <h3>既往成功对照</h3>
    <p>V5.5 曾用两份同格式合成表验证一次分析、保留零值和确认前项目不变。一次单独的预算回放也验证了改额与撤销。这里的交互不代表新系统通过了相同测试。</p>
    <h3>评审时请留意</h3>
    <p>缺项是否足够醒目？找原行需要几步？回看旧答复时，能否分清当时的资料与当前情景？</p>
    </div>`);
}
