"use strict";
function forecastContext() {
  const rec = records[state.record];
  const all = units(state.record);
  const rows = all.filter(u => state.direction === "全部" || state.direction === u.direction);
  const valid = rows.filter(u => u.available);
  const missing = all.filter(u => u.issue);
  const inventory = state.turn === 0;
  const hasTable = !inventory && state.record !== "assessed";
  const trace = !inventory && (state.turn > 1 || !!state.followup);
  const count = all.filter(u => u.available).length;
  const high = valid.slice().sort((a,b) => (b.trend[2]-b.trend[7])-(a.trend[2]-a.trend[7]))[0];
  return {rec,all,rows,valid,missing,inventory,hasTable,trace,count,high};
}
function forecastAnswer(c) {
  if (c.inventory) return `有 12 个沥青路段单元的资料，覆盖上下行 K12–K18。${c.missing.length
    ? "其中 <strong>2 段缺少可比基期</strong>，其余 10 段具备本例所需数据。"
    : "<strong>12 段均有可比基期。</strong>本轮只盘点资料。"}`;
  if (!c.hasTable) {
    const answer = [
      "", "只完成了资料评估，<strong>尚未生成五年预测表</strong>。12 段中有 10 段具备可比基期，另 2 段待补。",
      "这次只查到资料评估，<strong>没有可展示的预测结果</strong>。可以沿用原条件继续。",
      "已确认范围为<strong>全部 12 段</strong>，仍按 2025 年基期看未来五年。现有记录没有预测表。",
      "上次把资料评估当成了预测完成。核对记录后确认，<strong>五年预测没有执行</strong>，因此没有结果表。"
    ];
    return state.followup === "missing" ? "两段的基期需要补齐，详见下表。其余 10 段也还没有生成预测结果。" : answer[state.turn];
  }
  const completed = c.count === 12;
  const t = `<strong>${c.count} / 12 段</strong>${completed ? "已全部完成五年推演。" : "已完成五年推演，另 2 段缺少可比基期。"}`;
  if (state.followup === "missing") return completed
    ? "12 段都有可比基期，未发现缺项。下面可以逐段查阅基期与五年记录。"
    : "<strong>上行 K14–K15、下行 K16–K17</strong> 缺少可比基期。缺项未计入方向均值。";
  if (state.followup === "fall") return `${state.direction === "全部" ? "可算路段中，" : "该方向中，"}<strong>${c.high.direction} ${c.high.station}</strong> 的预计降幅最大，从 ${decimal(c.high.trend[2])} 降到 ${decimal(c.high.trend[7])}，下降 ${decimal(c.high.trend[2]-c.high.trend[7])} 分。`;
  const range = state.direction === "全部" ? "可算路段" : state.direction + " " + c.valid.length + " 段";
  const mean = `${range}的平均 PCI 预计从 2025 年的 <b>${decimal(average(c.valid,2))}</b> 降至 2030 年的 <b>${decimal(average(c.valid,7))}</b>。`;
  if (state.turn === 3) return state.direction === "全部"
    ? `已展开<strong>上下行全部 12 段</strong>，沿用 2025 年基期与原情景。${c.count * 5} 个年度值可查${completed ? "。" : "，2 段未算，原因列在表内。"}`
    : `全部 12 段中，当前筛选了<strong>${state.direction} 6 段</strong>。其中 ${c.valid.length} 段有五年结果，沿用 2025 年基期。`;
  if (state.turn === 4) return `核对了 ${c.rec.run} 的记录，${t}已打开当时的结果，没有重新计算。`;
  if (state.turn === 2) return `已调出 ${c.rec.version} 的逐段结果。${t}`;
  return t + mean;
}
function forecastResources(c) {
  const inventory = c.inventory;
  const reference = [{title:"检测原表",note:`${c.rec.version} · 2025 年基期 · 12 段`,action:"source",icon:"FileSpreadsheet"},
    {title:"范围与计算口径",note:"上下行分列 · 单元等权",action:"scope",icon:"Ruler"}];
  const quality = {title:"资料核对表",note:`${12-c.missing.length} 段可比 · ${c.missing.length} 段待补`,action:"quality",icon:"ClipboardList"};
  const gaps = {title:"基期缺项",note:"2 段 · 可定位到原表",action:"gaps",icon:"FileSearch"};
  const details = {title:"五年 PCI 明细",note:`12 段 · ${c.count * 5} 个年度值`,action:"all-table",icon:"Sheet"};
  const assets = c.hasTable ? [details] : [quality];
  if (c.missing.length) assets.push(gaps);
  const step = (title,note,detail,kind="done") => ({title,note,detail,kind});
  const scope = step("核对项目范围","上下行 · 12 个路段单元",
    `项目资料 ${c.rec.version}，K12–K18。每个方向 6 个单元，每段 1 km。没有拆分至车道。`);
  const baseline = step("检查基期数据",c.missing.length ? "10 段可比，2 段待补" : "12 段均有可比基期",
    c.missing.length ? "上行一段缺值，下行一段只有整幅汇总。缺项单列，不用均值填补。" :
      "V4 示例补齐两段独立的基期资料。V3 原记录保持不变。",c.missing.length ? "warn" : "done");
  const task = step("定位上次委托",`${c.rec.version} · 2026–2030 年`,"沿用同一项目的资料版本、基期与目标年份，不改动原条件。");
  const inspect = step("查找历史成果",c.hasTable ? `已找到 ${c.rec.run} 逐段表` : "只找到资料评估",
    c.hasTable ? "按记录号读取该版本的已有结果。本次回看没有重新计算。" :
    "评估只回答资料能否用于规划，没有逐段逐年结果。",c.hasTable ? "done" : "warn");
  const verify = step("核对逐年明细",`${c.count} 段 × 5 年，共 ${c.count * 5} 个值`,
    `逐段核对范围与 2026–2030 年份。${c.missing.length ? "另有 10 个位置留空，未挤入汇总。" : "全部 60 个位置都有示例值。"}`);
  let steps;
  if (inventory) steps = [scope,baseline,step("整理资料清单","已列出来源和缺项","本轮只检查资料，不生成预测结果。")];
  else if (!c.hasTable) steps = [c.trace ? task : scope,c.trace ? inspect : baseline,
    ...(c.trace ? [] : [step("完成资料评估","仅判断资料是否可用","评估完成不能证明执行过预测。")]),
    step("五年预测未执行","无逐段成果可展示","此记录停在评估。可以切换到另一条示例查看部分结果。","idle")];
  else if (c.trace) steps = [task,inspect,step("核对展示范围",state.turn === 3 ? "已包含上下行全部 12 段" : `已核对 ${c.count * 5} 个年度值`,
    "只展示已有成果。切换方向或查看原表不会改变当时的预测条件。"),
    step("打开已有结果",c.missing.length ? "保留 2 段缺项" : "完整保留 12 段","本轮直接读取，无新增预测和模型调用。")];
  else steps = [scope,baseline,step("五年衰减推演",`2026–2030 年 · ${c.rec.run}`,
    c.count === 12 ? "V4 示例中旧十段的输入未变，沿用其曲线，并补充新两段。未实际运行模型。" :
      "示意在无新增养护情景下，给出可算单元的逐年值。数值已预置，未实际运行模型。"),
    verify,step("整理预测成果",c.missing.length ? "逐段明细与缺项清单" : "逐段明细与方向趋势","图表和路段带读取同一份示例数据，预测值不会写回原表。")];
  return {steps,evidence:reference,artifacts:assets};
}
function reviewHeader() {
  return `<div class="replay-box">
    <div class="row between"><b>${icon("History",15)} 五轮回放 · ${records[state.record].label}</b>
    ${btn("current",icon("ArrowLeft",14)+"返回当前轮次","btn link")}</div>
    <div class="replay-steps">${["盘点","计算","展示","全部","核对"].map((s,i)=>
      btn("turn",`${i+1} ${s}`,"turn-btn",i,pressed(state.turn===i))).join("")}</div>
    <p><b>旧答复</b> ${oldReplies[state.turn]}</p>
    </div>`;
}
function forecastFooter(c) {
  if (state.history) {
    const last = state.turn === questions.length - 1;
    return `<div class="foot-inner replay-foot"><span>${icon("LockKeyhole",14)} 回看第 ${state.turn+1} / 5 轮</span>
      <div class="row">${btn("turn","上一轮","btn",state.turn-1,state.turn===0?"disabled":"")}
      ${last ? btn("current","退出回放","btn primary") : btn("turn","下一轮"+icon("ArrowRight",14),"btn primary",state.turn+1)}</div></div>`;
  }
  const prompts = [{id:"all",text:"所有路段"}];
  if (c.missing.length) prompts.push({id:"missing",text:"哪两段缺资料？"});
  if (c.hasTable) prompts.push({id:"fall",text:"哪段降幅最大？"});
  if (!c.hasTable) prompts.push({id:"show",text:"展示预测结果"});
  return `<div class="foot-inner">
    <div class="suggestions">${prompts.map(x=>btn("ask",x.text,"chip",x.id)).join("")}</div>
    <form id="ask-form" class="ask">
      <input id="prompt" aria-label="示例追问" autocomplete="off" maxlength="90" placeholder="追问示例，例如“所有路段”" value="${escapeHTML(state.draft)}">
      <button type="submit" class="send" aria-label="发送示例追问">${icon("ArrowUp",19)}</button>
    </form>
    ${state.promptError ? `<p class="form-error" role="alert">${state.promptError}</p>` : ""}
    </div>`;
}
function forecastScene() {
  const c = forecastContext();
  const status = c.inventory ? "只盘点资料" : !c.hasTable ? "未生成预测表" :
    c.count === 12 ? "全部完成 · 12 / 12" : "部分完成 · 10 / 12";
  const name = {fall:"哪段降幅最大？",missing:"哪两段缺资料？"}[state.followup] || questions[state.turn];
  const missingView = state.followup === "missing" && c.missing.length;
  const body = (!c.hasTable || missingView)
    ? qualityCard(c) : trendCard(c);
  return {question:name, answer:forecastAnswer(c), body, ...forecastResources(c), footer:forecastFooter(c),
    version:c.rec.version, turn:state.followup ? "补充追问" : `第 ${state.turn + 1} 轮`,status,
    before:state.history ? reviewHeader() : ""};
}
function qualityCard(c) {
  return `<article class="card quality">
    <div class="card-head"><h2>基期资料核对</h2>${btn("source","查看原表"+icon("ArrowUpRight",14),"btn link")}</div>
    <div class="quality-body"><p>2025 年 · 12 个单元，${12-c.missing.length} 个可比</p>
    <div class="quality-track" aria-hidden="true">${c.all.map(u=>`<i class="${u.issue?"gap":""}"></i>`).join("")}</div>
    ${state.turn === 3 && !c.hasTable ? assessedRows(c) : gapList(c)}
    ${!c.hasTable && !c.inventory ? `<div class="notice">${icon("Info",16)}<span>本条记录仅有评估。切换到部分算完示例，可预览继续计算后的界面。</span></div>` : ""}
    <div class="row">${state.history ? "" : !c.hasTable && state.record === "assessed" ?
      btn("record","查看部分算完示例"+icon("ArrowRight",15),"btn primary","partial") :
      btn("ask",c.inventory?"查看计算委托":"返回趋势图","btn primary","calculate")}</div>
    </div></article>`;
}
function assessedRows(c) {
  return `<div class="scroll-table assessment-list"><table><thead><tr><th>路段</th><th>2025 年基期</th><th>五年预测</th></tr></thead>
    <tbody>${c.all.map(u=>`<tr><td>${sourceButton(u)}</td><td>${u.issue ? "待补" : "可比"}</td><td>未生成</td></tr>`).join("")}</tbody></table></div>`;
}
function gapList(c) {
  return c.missing.length ? c.missing.map(r=>fileLink({action:"unit",value:r.id,title:r.direction+" "+r.station,note:r.issue,icon:"CircleAlert"})).join("")
    : '<div class="notice">12 个单元的 2025 年可比基期已齐。</div>';
}
function trendCard(c) {
  const directionChoice = `<label class="direction"><span class="sr">筛选方向</span><select id="direction" data-change="direction">
    ${["全部","上行","下行"].map(d=>`<option value="${d}" ${state.direction===d?"selected":""}>${d==="全部"?"上下行":d}</option>`).join("")}</select>${icon("ChevronDown",13)}</label>`;
  return `<article class="card forecast">
    <div class="card-head"><h2>路面破损状况指数 <span>PCI</span></h2>
      <div class="row card-actions">
        <div class="segmented">${[["trend","趋势"],["table","明细"]].map(([k,v])=>btn("view",v,"segment",k,pressed(k===state.view))).join("")}</div>
        ${toolButton("expand","Maximize2","展开宽表")}
      </div></div>
    <div class="chart-options"><div class="legend">
    ${state.view === "trend" ? `<span class="line-sample">历史</span><span class="line-sample dashed">预测</span>
      <span class="range">无新增养护</span>` :
      `<span>${c.rows.length} 段 · ${c.valid.length*5} 个预测值</span>${btn("sort",(state.sort==="station"?"按降幅":"按桩号")+icon("ArrowDownUp",12),"btn link small")}`}
    </div>${directionChoice}</div>
    ${state.view === "trend" ? `<div id="chart" role="group" aria-label="历史与预测 PCI，按年份查看"></div>
      <div class="strip"><div class="strip-header"><h3>2030 年逐段 PCI</h3><span>点击路段查看原表 ${icon("ChevronRight",12)}</span></div>
      ${stationStrip(c)}</div>` : forecastTable(c.rows)}
    </article>`;
}
function stationStrip(c) {
  const label = r => `${r.direction} ${r.station}，${r.available?decimal(r.trend[7]):"待补"}，查看原表`;
  const cells = ["上行","下行"].map(dir => {
    const rows = c.rows.filter(u=>u.direction === dir);
    if (!rows.length) return "";
    return `<div class="band"><span>${dir}</span><div>${rows.map(r=>{
      const intensity = r.available ? Math.min(36, Math.max(8, Math.round(7+(r.trend[7]-75)*2.2))) : 0;
      return btn("unit",r.available?decimal(r.trend[7]):"待补","cell"+(r.available?"":" gap"),r.id,
        `aria-label="${label(r)}" style="--strength:${intensity}%"`);
    }).join("")}</div></div>`;
  }).join("");
  return `${cells}<div class="stations">${[12,13,14,15,16,17,18].map(v=>`<span>K${v}</span>`).join("")}</div>`;
}
function drawChart() {
  const host = $("chart");
  if (!host || state.scene !== "forecast") return;
  const {valid} = forecastContext();
  const w = Math.floor(host.clientWidth);
  if (w < 100 || !valid.length) return;
  const h = w < 450 ? 196 : Math.min(239, Math.max(190, Math.round(innerHeight * .236)));
  const left = 29, right = w < 410 ? 42 : 72, top = 14, base = h - 29;
  const x = i => left + (w - left - right)*i/7;
  const y = v => base - (v - 76) * (base-top) / 22;
  const series = ["上行","下行"].map((dir,i)=>{
    const subset = valid.filter(r=>r.direction === dir);
    return subset.length ? {dir,cls:i?"down":"up",size:subset.length,values:years.map((_,j)=>average(subset,j))} : null;
  }).filter(Boolean);
  const points = (values,from,to) => values.map((v,j)=>j<from||j>to?"":`${x(j).toFixed(1)},${y(v).toFixed(1)}`).join(" ").trim();
  const ticks = [80,85,90,95];
  const active = state.inspectYear;
  const activeText = i => `${years[i]} · ${i<=2?"历史":"预测"}　${series.map(s=>s.dir+" "+decimal(s.values[i])).join("　")}`;
  const line = s => `<g class="${s.cls}">
    <polygon points="${x(0)},${base} ${points(s.values,0,7)} ${x(7)},${base}" fill="url(#fade-${s.cls})"/>
    <polyline points="${points(s.values,0,2)}" class="series"/>
    <polyline points="${points(s.values,2,7)}" class="series" stroke-dasharray="6 5"/>
    ${s.values.map((v,i)=>`<circle cx="${x(i)}" cy="${y(v)}" r="${i===active?5:i===7?3.8:3}" class="pt ${i<=2?"solid":""}"/>`).join("")}
    <text x="${x(7)+9}" y="${y(s.values[7])+4}" class="end-label">${w<410?"":s.dir+" "}${decimal(s.values[7])}</text>
    </g>`;
  host.innerHTML = `<svg viewBox="0 0 ${w} ${h}" aria-hidden="true" width="${w}" height="${h}">
    <defs>${series.map(s=>`<linearGradient id="fade-${s.cls}" x1="0" x2="0" y1="0" y2="1">
      <stop offset="0%" stop-color="var(--${s.cls})" stop-opacity=".105"/><stop offset="98%" stop-color="var(--${s.cls})" stop-opacity=".005"/>
      </linearGradient>`).join("")}</defs>
    ${ticks.map(t=>`<text x="1" y="${y(t)+4}">${t}</text><path d="M${left},${y(t)} H${x(7)}" class="grid-line"/>`).join("")}
    <path d="M${x(2)},${top-7} V${base}" class="grid-line cutoff"/>
    ${series.map(line).join("")}
    ${active != null ? `<path d="M${x(active)},${top} V${base}" class="cursor-line"/>` : ""}
    ${years.map((yr,i)=>`<text text-anchor="middle" x="${x(i)}" y="${h-8}" class="${i===2?"base-year":""}">${w<390 && ![0,2,4,7].includes(i)?"":yr}</text>`).join("")}
    </svg>
    ${w<410 ? `<div class="mobile-legend">${series.map(s=>`<b class="${s.cls}">● ${s.dir} ${s.size} 段</b>`).join("")}</div>` : ""}
    <div class="chart-actions" style="left:${left-12}px;right:${right-12}px">${years.map((yr,i)=>
      btn("inspect","", "hit",i, `aria-label="${activeText(i)}" style="left:${(x(i)-left+12)/(w-right-left+24)*100}%" ${pressed(i===active)}`)).join("")}</div>
    <div class="plot-tip" ${active==null?"hidden":""}>${active!=null?activeText(active):""}</div>`;
}
function sourceButton(r) {
  return btn("unit",`${r.direction} ${r.station} ${icon("ArrowUpRight",12)}`,"btn link source-link",r.id);
}
function forecastTable(rows, wide = false) {
  const sorted = rows.slice();
  if (state.sort === "fall") sorted.sort((a,b)=>
    (b.available ? b.trend[2]-b.trend[7] : -1)-(a.available ? a.trend[2]-a.trend[7] : -1));
  const start = wide ? 0 : 2;
  return `<div class="scroll-table data-table"><table>
    <thead><tr><th>方向与桩号</th>${years.slice(start).map((yr,j)=>`<th class="${j+start>2?"future":""}">${yr}${j+start===2?" 基期":""}</th>`).join("")}<th>降幅</th></tr></thead>
    <tbody>${sorted.map(r=>`<tr><td>${sourceButton(r)}</td>${r.available ?
        r.trend.slice(start).map((v,i)=>`<td class="${i+start>2?"future":""}">${decimal(v)}</td>`).join("")+
        `<td>${decimal(r.trend[2]-r.trend[7])}</td>` :
        r.trend.slice(start,3).map(v=>`<td>${decimal(v)}</td>`).join("") + `<td colspan="6" class="reason">未算 · ${r.issue}</td>`}</tr>`).join("")}</tbody>
    </table></div>
    <div class="table-foot">${rows.length} 个单元 · 2026–2030 年为预测值 · 降幅取基期减 2030 年</div>`;
}
function sourceTable(c) {
  return `<p class="muted small">青岚高速西段 · ${c.rec.version} · 2025 年 · 点选桩号查看对应表格位置</p>
  <div class="scroll-table"><table><thead><tr><th>方向与桩号</th><th>工作表</th><th>行号</th><th>PCI 原值</th><th>可比性</th></tr></thead>
  <tbody>${c.all.map(u=>`<tr><td>${sourceButton(u)}</td><td>${sheetFor(u)}</td><td>${u.row}</td><td>${u.issue?(u.id===2?"空白":"整幅 90.4"):decimal(u.trend[2])}</td>
    <td>${u.issue ? "待补":"可比"}</td></tr>`).join("")}</tbody></table></div>`;
}
function sheetFor(u) {
  if (u.issue && u.id===10) return "整幅汇总";
  return u.direction + "检测";
}
function unitDetails(id) {
  const c = forecastContext();
  const r = c.all[id];
  const base = r.issue ? (id===2?"空白":"90.4（整幅）") : decimal(r.trend[2]);
  const sheet = sheetFor(r);
  const source = `${c.rec.version} · 西段检测_2025.xlsx · ${sheet} · F${r.row}`;
  rememberList();
  openModal(`${r.direction} ${r.station}`,`<div class="unit-detail stack">
    ${modalParent ? btn("modal-back",icon("ArrowLeft",14)+"返回清单","btn link back-list") : ""}
    <div class="muted">青岚高速西段 · 沥青 · 1 km · ${r.issue && id===10?"待核对方向":"按方向汇总"}</div>
    <div class="source-box"><h3>${icon("FileSpreadsheet",16)} 原表位置</h3><p>${source}</p>
      <div class="scroll-table"><table><thead><tr><th>行</th><th>方向</th><th>区间</th><th>年份</th><th>PCI 原值</th></tr></thead>
      <tbody><tr><td>${r.row}</td><td>${r.issue && id===10?"整幅":r.direction}</td><td>${r.station}</td><td>2025</td><td><mark>${base}</mark></td></tr></tbody></table></div></div>
    ${r.issue ? `<p class="notice warn">${r.issue} 此处不填零，也不代入其他方向的值。</p>` : ""}
    ${!c.hasTable ? "<p>该轮未生成预测表。</p>" : r.available ?
      `<h3>2026–2030 年 PCI · ${c.rec.run}</h3><div class="unit-values">${r.trend.slice(3).map((v,i)=>
        `<div><small>${2026+i}</small><b>${decimal(v)}</b></div>`).join("")}</div>
      <p class="small muted">${state.record === "complete" ? (baselineIssues[id] ? "V4 补齐基期后新增的示例轨迹。" : "V4 沿用了本段 V3 的示例轨迹。") : "示例采用无新增养护情景。"}预测与原值分开保存。</p>` :
      "<p>本段五个年度位置均留空。</p>"}
    </div>`);
}
