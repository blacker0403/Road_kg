"use strict";
// The drawer and modal are native dialogs. Keep a single active view of each panel.
let drawerOpener;
function drawer(side) {
  drawerOpener = document.activeElement;
  const d = $("drawer");
  state.drawer = side;
  d.className = side;
  d.setAttribute("aria-label",side === "rail" ? "项目与示例" : "本轮详情");
  d.innerHTML = side === "rail" ? navigation(true) :
    inspector(({import:importScene,forecast:forecastScene,budget:budgetScene})[state.scene](),true);
  d.showModal();
  d.querySelector('[data-action="close"]').focus();
}
function closeDrawer() {
  state.drawer = "";
  if ($("drawer").open) $("drawer").close();
  $("drawer").replaceChildren();
  if (drawerOpener && !$("modal").open) focusEquivalent(drawerOpener);
  drawerOpener = null;
}
$("drawer").addEventListener("cancel",event=>{ event.preventDefault(); closeDrawer(); });
$("drawer").addEventListener("close",()=>{ if (!$("drawer").open && state.drawer) closeDrawer(); });
function changeTab(value,button) {
  const scene = ({import:importScene,forecast:forecastScene,budget:budgetScene})[state.scene]();
  state.tab = value;
  $("inspector").innerHTML = inspector(scene);
  if (state.drawer==="inspector") $("drawer").innerHTML = inspector(scene,true);
  focusEquivalent(button);
  announce(tabs[value]);
}
for (const dialog of [$("drawer"),$("modal")]) {
  dialog.addEventListener("click", e=>{
    if (e.target !== dialog) return;
    const b = dialog.getBoundingClientRect();
    if (e.clientX < b.left || e.clientX > b.right || e.clientY < b.top || e.clientY > b.bottom) dialog.close();
  });
}
let bookmark;
function captureForecast() {
  return Object.fromEntries(["record","turn","view","direction","sort","tab","inspectYear","followup","draft","promptError"].map(k=>[k,state[k]]));
}
function resetForecast(options = {}) {
  Object.assign(state, {turn:1,followup:"",view:"trend",direction:"全部",sort:"station",tab:"steps",
    inspectYear:null,draft:"",promptError:""}, options);
}
function endHistory() {
  if (state.history) Object.assign(state,bookmark.snapshot,{history:false});
}
function jump(scene,record) {
  closeModal();
  closeDrawer();
  state.scroll[state.scene] = state.history ? bookmark.y : $("scroll").scrollTop;
  endHistory();
  state.scene = scene;
  state.tab = "steps";
  if (record) resetForecast({record});
  render({top:true});
  $("scroll").scrollTop = record ? 0 : state.scroll[scene] || 0;
}
function startHistory() {
  closeDrawer();
  if (state.scene !== "forecast") jump("forecast");
  if (!state.history) {
    bookmark = {snapshot:captureForecast(),y:$("scroll").scrollTop};
    resetForecast({history:true,turn:0});
  }
  render({top:true});
}
function follow(id) {
  const turns = {all:3,show:2,check:4,calculate:1,inventory:0};
  const followup = ["missing","fall"].includes(id) ? id : "";
  const turn = turns[id] ?? 2;
  const direction = id === "fall" ? state.direction : "全部";
  // Viewing history does not overwrite the working turn when a preset is explored.
  resetForecast({turn,followup,direction,view:id === "all" || id === "fall" ? "table" : "trend",
    sort:id === "fall" ? "fall" : "station"});
  render({top:true});
}
function inspectYear(i) {
  state.inspectYear = state.inspectYear===i ? null : i;
  const active = document.activeElement;
  drawChart();
  focusEquivalent(active);
  announce($("chart").querySelector(".plot-tip").textContent || "已关闭读数");
}
function forecastAction(action,value) {
  const c = forecastContext();
  switch (action) {
    case "history": return startHistory();
    case "turn": resetForecast({turn:+value,view:+value===3?"table":"trend"}); break;
    case "current": {
      closeDrawer();
      endHistory();
      render();
      $("scroll").scrollTop = bookmark.y;
      return;
    }
    case "ask": return follow(value);
    case "view": state.view = value; break;
    case "sort": state.sort = state.sort==="station"?"fall":"station"; break;
    case "unit": return unitDetails(+value);
    case "inspect": return inspectYear(+value);
    case "expand": case "all-table":
      if (!c.hasTable) return;
      return openModal("五年 PCI 明细",`<p class="muted">青岚高速西段 · ${c.rec.version} / ${c.rec.run} · 无新增养护 · 单位为分</p>`+
        forecastTable(action==="expand" ? c.rows : c.all,true), true);
    case "source": case "quality": return openModal("2025 年检测原表",sourceTable(c),true);
    case "gaps": return openModal("基期缺项",gapList(c));
    case "scope": return openModal("范围与计算口径",`<div class="stack">
      <p><strong>青岚高速西段，K12–K18。</strong>每个方向 6 段，每段 1 km。路线长 6 km，合计 12 方向公里。</p>
      <p>以 2025 年为基期，目标年份为 2026–2030。2023–2025 年为合成历史值。资料 ${c.rec.version} 有 ${12-c.missing.length} 段可比。</p>
      <p>${c.hasTable ? "同一组可比单元逐年等权平均，按方向分别绘图。正文按当前筛选范围汇总，缺段不参与均值。显示保留一位小数。"
          : "只有资料核对记录，未生成五年预测，不能用评分均值替代预测。"}</p>
      <p class="notice">轨迹和记录均为预置示例，不代表模型精度或实际路况。</p></div>`);
    default: return;
  }
  render({top:action==="turn"});
}
document.addEventListener("click",e=>{
  const button = e.target.closest("[data-action]");
  if (!button || button.disabled) return;
  const {action,value} = button.dataset;
  if (action.startsWith("im-")) return importAction(action,value,button);
  if (action.startsWith("bd-")) return budgetAction(action,value,button);
  switch(action) {
    case "close": return $("modal").open ? closeModal() : closeDrawer();
    case "guide": return guide();
    case "modal-back": return returnToList();
    case "nav": return drawer("rail");
    case "details":
      if (isMobile.matches) return drawer("inspector");
      state.right = !state.right;
      render();
      return;
    case "scene": return jump(value);
    case "record": return jump("forecast",value);
    case "tab": return changeTab(value,button);
    default: return forecastAction(action,value);
  }
});
document.addEventListener("change",e=>{
  const el = e.target, key = el.dataset.change || "";
  if (key.startsWith("im-")) return importChange(el);
  if (key.startsWith("bd-")) return budgetChange(el);
  if (key === "direction") {
    state.direction=el.value;
    state.inspectYear=null;
    render();
  }
});
document.addEventListener("input",e=>{
  if (e.target.id === "prompt") {
    state.draft = e.target.value;
    state.promptError = "";
    document.querySelector(".form-error")?.remove();
  }
});
document.addEventListener("submit",e=>{
  e.preventDefault();
  if (e.target.id !== "ask-form") return;
  const t = state.draft.trim().replace(/[，。？?,！!\s]/gu,"");
  const known = {
    所有路段:"all",全部路段:"all",所有:"all",全部:"all",哪两段缺资料:"missing",哪些路段缺资料:"missing",
    哪段降幅最大:"fall",降幅最大:"fall",展示预测结果:"show",给我看看刚才的预测结果:"show",
    你不是算了吗给我看:"check",盘点一下现有资料还缺什么:"inventory",用现有数据预测未来五年各路段的PCI:"calculate"
  };
  if (Object.hasOwn(known,t) && (known[t] !== "fall" || forecastContext().hasTable)) follow(known[t]);
  else {
    state.promptError = "离线示例仅支持预设追问，请试试上方选项。";
    render();
    $("prompt").focus();
  }
});
let chartWidth = 0;
const observer = new ResizeObserver(()=>{
  if ($("chart") && chartWidth!==$("chart").clientWidth) {
    chartWidth=$("chart").clientWidth;
    drawChart();
  }
});
observer.observe($("thread"));
window.addEventListener("resize",()=>{
  if ((state.drawer==="rail" && !isCompact.matches) || (state.drawer==="inspector" && !isMobile.matches)) closeDrawer();
  drawChart();
});
render();
