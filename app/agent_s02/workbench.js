"use strict";
(() => {
const $ = id => document.getElementById(id);
const esc = x => String(x ?? "").replace(/[&<>"']/g,c=>({
  "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
})[c]);
const icon = (name,size=16) => name==="brand" ?
  '<svg aria-hidden="true" class="brand-mark" viewBox="0 0 36 36"><rect width="36" height="36" rx="10" fill="#0b7261"/><path d="M5 28 14.5 9h4L13 28zM23 28 19 9h2.5L31 28z" fill="white"/><path d="M17.3 28l.7-5m.3-3 .4-4m.15-2 .15-3" stroke="white" stroke-width="1.5"/></svg>'
  : `<svg class="icon" aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${shapes[name]}</svg>`;
const btn = (action,label,css="btn",attrs="") =>
  `<button type="button" data-action="${action}" class="${css}" ${attrs}>${label}</button>`;
const option = (id,label) => `<option value="${esc(id)}">${esc(label)}</option>`;
const pathPart = id => encodeURIComponent(id);
const clock = value => {
  const d = new Date(value);
  return Number.isNaN(d.valueOf()) ? "" : d.toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit",hour12:false});
};
const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));
const terminal = new Set(["completed","failed","cancelled","superseded"]);
const statuses = {
  queued:"排队中",running:"进行中",pause_requested:"正在暂停",paused:"已暂停",cancel_requested:"取消中",
  completed:"已结束",failed:"执行失败",cancelled:"已取消",superseded:"已被新轮次替代",
  pending:"待处理",answered:"已答复",displayed:"已展示",clarify:"需补充",not_found:"未找到",
  verified:"已核验",partial:"部分完成",blocked:"受阻",
};
const shortState = run => statuses[run.status==="completed"?run.turn_status:run.status] || "读取中";
const scopeOf = unit => [unit.direction,unit.station,unit.lane].filter(Boolean).join(" ");
const defaultView = () => ({page:1,size:6,direction:"全部",sort:"station",result:null});
const quick = {
  fact:"查询已选范围的 PCI。",assessment:"查看资料评估",forecast:"查看已有五年预测",
  open:"查看本轮成果",trace:"追溯这条检测记录的原表位置。",steps:"刚才做过哪些操作？",
};
const small = matchMedia("(max-width:850px)");
const medium = matchMedia("(max-width:1100px)");
let config, workspace, modalTrigger, drawerTrigger, sourceTicket=0;
const unresolved = new Map();
const active = ws => workspace===ws;
const current = () => workspace?.records.get(workspace.viewing);
const locked = () => Boolean(workspace?.viewing && workspace.viewing!==workspace.latest);
const notify = message => { $("live").textContent=message; };
document.querySelectorAll("[data-icon]").forEach(el=>{el.innerHTML=icon(el.dataset.icon);});

class ServiceError extends Error {
  constructor(status,detail) {
    super(typeof detail==="string" ? detail : "请求未能完成，请检查输入或刷新页面。");
    this.status = status;
  }
}
async function request(path, {project,body,query={}}={}) {
  const qs = new URLSearchParams(project?{project_id:project,...query}:query);
  const headers = {Accept:"application/json"};
  if (config) headers["X-S02-Token"]=config.token;
  if (body) headers["Content-Type"]="application/json";
  const abort = new AbortController();
  const timer = setTimeout(()=>abort.abort(),15000);
  try {
    const response = await fetch("/api/s02"+path+(qs.size?"?"+qs:""),{
      method:body?"POST":"GET",headers,cache:"no-store",credentials:"same-origin",
      signal:abort.signal,body:body?JSON.stringify(body):undefined,
    });
    if (!response.ok) {
      const error=await response.json().catch(()=>({}));
      throw new ServiceError(response.status,error.detail);
    }
    return await response.json();
  } finally { clearTimeout(timer); }
}
function warn(message,action,label) {
  $("notice").hidden=!message;
  $("notice").innerHTML=message ? `<span>${esc(message)}</span>${action ? btn(action,label,"link") : ""}` : "";
}
function messageFor(error) {
  return error instanceof ServiceError ? error.message : "未能连接工作台。请检查本机服务。";
}
function hasScope(run,ws) {
  return run.project_id===ws.project.id && run.version===ws.project.version;
}
function validArtifact(artifact,run,ws) {
  if (!artifact || artifact.verified!==true || !hasScope(artifact,ws) || artifact.id!==run.artifact_id) return false;
  const payload=artifact.payload;
  if (artifact.kind==="assessment") return typeof payload?.summary==="string";
  return artifact.kind==="fact" && payload?.year===run.year && payload.unit_id===run.unit_id && Array.isArray(payload.rows);
}
function freshRecord(run) {
  return {run,events:[],artifact:null,source:null,view:defaultView(),polling:false,loaded:false};
}
const ownsRecord = (ws,rec) => active(ws) && ws.records.get(rec.run.run_id)===rec;
function discardDenied(ws,error) {
  if (!active(ws) || !(error instanceof ServiceError) || ![401,403,404,409].includes(error.status)) return false;
  // Invalidate every outstanding read before clearing the last visible receipt.
  ws.historyTicket++;
  ws.records.clear();
  ws.history=[];
  ws.viewing=ws.latest=null;
  ws.ready=false;
  closeOverlays();
  for (const id of ["thread","detail-body","history","turn","live"]) $(id).replaceChildren();
  controlsEnabled();
  warn(messageFor(error),error.status===401 || error.status===403?"bootstrap":"refresh","重新读取");
  return true;
}
function controlsEnabled() {
  const ws=workspace;
  const disabled=!ws || !ws.ready || ws.submitting || unresolved.has(ws.project.id);
  const form=$("compose");
  form.hidden=locked();
  for(const item of form.elements) item.disabled=disabled;
  $("send").disabled=disabled || !$("question").value.trim();
  $("locked").hidden=!locked();
  if (locked()) {
    const newest=ws.records.get(ws.latest)?.run;
    $("locked").innerHTML=`<span>${icon("LockKeyhole",14)} 正在回看历史轮次</span>
      ${btn("latest","返回当前轮次"+(newest?" · "+esc(shortState(newest)):""),"btn primary")}`;
  } else $("locked").replaceChildren();
}
async function bootstrap() {
  warn("");
  controlsEnabled();
  try {
    config=await request("/bootstrap");
    if (!Array.isArray(config.projects) || !config.projects.length) throw new ServiceError(404,"没有已确认的沥青示例项目。");
    $("project").innerHTML=config.projects.map(p=>option(p.id,p.name)).join("");
    $("project").disabled=false;
    $("mode").textContent=config.mode==="qwen"?"内网 Qwen · 只读":"本地离线 · 只读";
    let remembered;
    try { remembered=sessionStorage.getItem("s02.project"); } catch { /* storage disabled */ }
    await switchProject(config.projects.find(p=>p.id===remembered) || config.projects[0]);
  } catch (error) {
    $("thread").textContent="暂时无法载入项目。";
    warn(messageFor(error),"bootstrap","重新连接");
  }
}
function resetScope(ws,run) {
  const p=ws.project;
  const allowed=run && (run.unit_id==="all" || p.units.some(u=>u.id===run.unit_id));
  $("unit").value=allowed ? run.unit_id : p.units[0]?.id || "all";
  $("year").value=String(run && p.years.includes(run.year)?run.year:Math.max(...p.years));
}
async function switchProject(project) {
  closeOverlays();
  warn("");
  const ws=workspace={project,records:new Map(),history:[],latest:null,viewing:null,tab:"work",
    ready:false,submitting:false,historyTicket:0,scopeRevision:0};
  try { sessionStorage.setItem("s02.project",project.id); } catch { /* storage disabled */ }
  $("project").value=project.id;
  $("project-info").textContent=`沥青路面 · ${project.version}`;
  $("caption").textContent=project.name;
  $("question").value="";
  $("unit").innerHTML=project.units.map(u=>option(u.id,scopeOf(u))).join("")+option("all","所有路段");
  $("year").innerHTML=project.years.slice().sort((a,b)=>b-a).map(y=>option(y,y+" 年")).join("");
  resetScope(ws);
  $("thread").textContent="正在读取项目记录…";
  $("history").replaceChildren();
  $("detail-body").replaceChildren();
  $("turn").textContent="";
  controlsEnabled();
  await loadHistory(ws);
}
async function loadHistory(ws) {
  if (!ws || ws.submitting) return;
  const ticket=++ws.historyTicket;
  try {
    const {runs}=await request("/history",{project:ws.project.id});
    if (!active(ws) || ticket!==ws.historyTicket) return;
    const pin=locked() ? ws.viewing : null;
    closeOverlays();
    ws.records=new Map(runs.filter(r=>hasScope(r,ws)).map(run=>[run.run_id,freshRecord(run)]));
    ws.history=[...ws.records.keys()];
    ws.latest=ws.history[0] || null;
    ws.viewing=pin && ws.history.includes(pin) ? pin : ws.latest;
    if(!ws.ready) resetScope(ws,ws.records.get(ws.latest)?.run);
    ws.ready=true;
    warn("");
    if (unresolved.has(ws.project.id)) warn("上次提交尚未确认。","retry","按原请求重试");
    show();
    if (ws.latest) poll(ws,ws.records.get(ws.latest));
    if (locked()) poll(ws,current());
  } catch(error) {
    if (!active(ws) || ticket!==ws.historyTicket) return;
    if (discardDenied(ws,error)) return;
    if(!ws.ready) $("thread").textContent="尚未读取该项目的历史。";
    warn(messageFor(error),"refresh","重试");
  }
}
function view(id) {
  const ws=workspace;
  if(!ws?.records.has(id)) return;
  closeOverlays();
  ws.viewing=id;
  const rec=current();
  if (!rec.polling && !rec.busy) ws.records.set(id,freshRecord(rec.run));
  ws.tab="work";
  show();
  poll(ws,current());
}
function newRequest(intent,question,sourceId) {
  const ws=workspace;
  if(!ws?.ready || ws.submitting || locked() || unresolved.has(ws.project.id)) return;
  const body={
    project_id:ws.project.id,version:ws.project.version,request_id:crypto.randomUUID(),
    intent,question,unit_id:$("unit").value,year:Number($("year").value),
  };
  const prev=current();
  if(prev && !["fact","assessment","forecast"].includes(intent)) body.reference_run_id=prev.run.run_id;
  if (intent==="trace" || intent==="open") {
    if (!prev?.artifact) return;
    body.artifact_id=prev.artifact.id;
    body.unit_id=prev.run.unit_id;
    body.year=prev.run.year;
  }
  if(sourceId) body.source_id=sourceId;
  submit(ws,body);
}
async function submit(ws,body) {
  if(!ws || !body || ws.submitting || !active(ws)) return;
  ws.submitting=true;
  ws.historyTicket++;
  unresolved.set(ws.project.id,body);
  controlsEnabled();
  warn("");
  let sent, failure;
  for (let attempt=0;attempt<2;attempt++) {
    try {
      sent=await request("/runs",{body});
      break;
    } catch(error) {
      failure=error;
      if(error instanceof ServiceError && error.status<500) break;
      if(!attempt) await delay(240);
    }
  }
  ws.submitting=false;
  const rejected=failure instanceof ServiceError && failure.status<500;
  if (sent || rejected) unresolved.delete(ws.project.id);
  if(!active(ws)) {
    if (workspace?.ready && workspace.project.id===ws.project.id) loadHistory(workspace);
    return;
  }
  if (!ws.ready) return;
  if (!sent) {
    if (discardDenied(ws,failure)) return;
    if (rejected) warn(messageFor(failure));
    else warn("没有收到提交回执。重试将沿用原请求号。","retry","按原请求重试");
    controlsEnabled();
    return;
  }
  const pinned=locked();
  const run={...body,run_id:sent.run_id,status:"queued",seq:0};
  const rec=ws.records.get(sent.run_id) || freshRecord(run);
  if (body.intent==="ask" || body.intent==="fact") rec.scopeRevision=ws.scopeRevision;
  ws.records.set(sent.run_id,rec);
  ws.history=[sent.run_id,...ws.history.filter(id=>id!==sent.run_id)];
  ws.latest=sent.run_id;
  if (!pinned) {ws.viewing=sent.run_id;ws.tab="work";}
  if (body.intent==="ask") $("question").value="";
  show();
  poll(ws,rec);
}
function scopedEvent(e,run) {
  return ["project_id","version","run_id","turn_id","task_id","session_id","revision"]
    .every(key=>e[key]==null || e[key]===run[key]);
}
function acceptSnapshot(ws,rec,data,after) {
  const {run,artifact,events,source}=data;
  if (!hasScope(run,ws) || run.run_id!==rec.run.run_id || events.some(e=>!scopedEvent(e,run))) {
    throw new ServiceError(409,"记录与当前项目或轮次不符，已停止展示。");
  }
  const merged=after ? rec.events.slice() : [];
  for (const event of events) {
    if (event.seq<=merged.length) continue;
    if (event.seq!==merged.length+1) return false;
    merged.push(event);
  }
  if (merged.length!==run.seq) return false;
  rec.events=merged;
  rec.run=run;
  rec.loaded=true;
  rec.invalid=Boolean((artifact || run.artifact_id) && !validArtifact(artifact,run,ws));
  if ((run.source_id && run.source_id!==source?.source_id) ||
      (source && (!artifact?.payload?.rows?.some(r=>r.source_id===source.source_id && r.unit_id===source.unit_id)
        || source.year!==run.year || (run.focus_unit_id && run.focus_unit_id!==source.unit_id)))) rec.invalid=true;
  if (rec.invalid) {
    rec.events=[];
    rec.view=defaultView();
    rec.queryTicket=(rec.queryTicket||0)+1;
    if (current()===rec) closeOverlays();
  }
  rec.artifact=rec.invalid ? null : artifact;
  rec.source=rec.invalid ? null : source;
  return true;
}
async function poll(ws,rec) {
  if(rec.polling || !ownsRecord(ws,rec)) return;
  rec.polling=true;
  let misses=0,full=false;
  try {
    while (ownsRecord(ws,rec) && (rec.run.run_id===ws.latest || rec.run.run_id===ws.viewing)) {
      const cursor=full?0:rec.events.length;
      const before=rec.run;
      const control=rec.command;
      try {
        const data=await request("/runs/"+pathPart(before.run_id),{project:ws.project.id,query:{after:cursor}});
        if (!ownsRecord(ws,rec)) return;
        if(control!==rec.command) continue;
        const first=!rec.loaded;
        if (!acceptSnapshot(ws,rec,data,cursor)) {
          if (full) throw new ServiceError(409,"步骤记录不连续，请重新获取。");
          full=true;
          continue;
        }
        full=false;
        const changed=first || misses || rec.invalid || before.status!==rec.run.status || before.seq!==rec.run.seq || rec.run.seq!==cursor;
        if (misses && current()===rec) warn("");
        misses=0;
        if (changed) {
          if (current()===rec) {
            if (!locked() && !rec.invalid && !isTrace(rec) && rec.scopeRevision===ws.scopeRevision &&
                (first || rec.run.year!==before.year || rec.run.unit_id!==before.unit_id)) resetScope(ws,rec.run);
            renderThread();
            renderInspector();
            notify(shortState(rec.run));
          }
          renderHistory();
          controlsEnabled();
        }
        if (rec.invalid || terminal.has(rec.run.status)) return;
        await delay(rec.run.status==="paused"?850:350);
      } catch (error) {
        if (!ownsRecord(ws,rec) || discardDenied(ws,error)) return;
        if (error instanceof ServiceError && error.status<500 || ++misses>3) {
          rec.disconnected=true;
          if (current()===rec) warn(messageFor(error),"reconnect","重新读取");
          return;
        }
        if (current()===rec) warn("连接中断，正在从上次收到的步骤继续。");
        await delay(450*misses);
      }
    }
  } finally { rec.polling=false; }
}
const commands=new Map([
  ["暂停","pause"],["先暂停","pause"],["继续","resume"],["恢复","resume"],
  ["取消","cancel"],["不要继续了","cancel"],
]);
const controlStates={
  pause:["queued","running"],resume:["paused"],cancel:["queued","running","pause_requested","paused"],
};
function command(action) {
  const rec=current();
  if (locked() || !workspace?.ready || workspace.submitting) return;
  $("question").value="";
  controlsEnabled();
  if (!rec || rec.invalid || terminal.has(rec.run.status)) return warn("当前轮没有正在执行的任务。");
  if (rec.busy || !controlStates[action].includes(rec.run.status)) return warn("当前状态不支持这条命令，请查看本轮进度。");
  control(action,rec.run.run_id);
}
async function control(action,runId) {
  const ws=workspace, rec=current();
  if(!rec || rec.run.run_id!==runId || rec.invalid || rec.busy || !controlStates[action].includes(rec.run.status)) return;
  rec.busy=true;
  warn("");
  renderThread();
  try {
    const result=await request("/runs/"+pathPart(rec.run.run_id)+"/"+action,{body:{project_id:ws.project.id}});
    if(!ownsRecord(ws,rec)) return;
    rec.command=(rec.command||0)+1;
    if (!terminal.has(rec.run.status)) rec.run={...rec.run,status:result.status};
    poll(ws,rec);
  } catch(error) {
    if (ownsRecord(ws,rec) && !discardDenied(ws,error) && rec===current()) warn(messageFor(error),"reconnect","重新读取");
  } finally {
    rec.busy=false;
    if(active(ws) && rec===current()) {renderThread();renderHistory();}
  }
}

// Rendering is deliberately split. Background progress must never replace a historical answer.
function show() {
  renderHistory();
  renderThread();
  renderInspector();
  controlsEnabled();
  $("viewport").scrollTop=0;
}
function renderHistory() {
  const ws=workspace;
  const old=$("history").scrollTop;
  $("history").innerHTML=ws.history.map(id=>{
    const {run,invalid}=ws.records.get(id);
    return `<button class="history-item" data-run="${esc(id)}" aria-current="${ws.viewing===id}" title="${esc(run.question)}">
      ${icon(terminal.has(run.status)?"MessageSquareText":"Clock3",16)}
      <span><b>${esc(run.question)}</b><small>${invalid?"核验异常":esc(shortState(run))}${run.created_at?" · "+clock(run.created_at):""}</small></span>
      </button>`;
  }).join("") || '<p class="history-empty">查询后可在这里回看每一轮。</p>';
  $("history").scrollTop=old;
}
function emptyScreen() {
  const p=workspace.project;
  const dirs=[...new Set(p.units.map(u=>u.direction))];
  const prompt="这段去年的 PCI 是多少？原表在哪？刚才做过哪些操作？";
  const strips=dirs.map(dir=>{
    const units=p.units.filter(u=>u.direction===dir);
    return `<div class="line"><span>${esc(dir)}</span><div>${units.map(u=>
      btn("pick",esc(u.station),"segment",
        `data-unit="${esc(u.id)}" aria-label="选择${esc(scopeOf(u))}" aria-pressed="${$("unit").value===u.id}"`)).join("")}</div></div>`;
  }).join("");
  return `<section class="welcome">
    <h2>想查哪一段路？</h2>
    <p>${esc(p.name)} · ${esc(p.years.slice().sort().join("、"))} 年检测资料</p>
    <div class="strip"><div class="between"><h3>选择检测单元</h3>
      ${btn("pick","所有路段","link",`data-unit="all" aria-pressed="${$("unit").value==="all"}"`)}</div>
      ${strips}
      <div class="between strip-note"><span>${esc(p.units.length)} 个单元 · 已确认示例</span>
        ${btn("fact","查询 PCI"+icon("ArrowRight",15),"btn primary")}</div>
    </div>
    <h3 class="try">也可以直接问</h3>
    ${btn("example",icon("MessageSquareText",17)+`<span>${prompt}</span>`+icon("ArrowUpRight",16),"suggestion")}
    </section>`;
}
function progress(rec) {
  const {run,busy}=rec;
  if(rec.invalid || terminal.has(run.status)) return "";
  const disabled=`data-control-run="${esc(run.run_id)}" ${busy?"disabled":""}`;
  const pause=controlStates.pause.includes(run.status);
  const hasControl=controlStates.cancel.includes(run.status) && rec.loaded;
  const number=workspace.history.length-workspace.history.indexOf(run.run_id);
  const target=locked() ? `<small>${esc(workspace.project.name)} · 仅控制第 ${number} 轮</small>` : "";
  return `<div class="progress between"><div><span>${icon(run.status==="paused"?"Pause":"Clock3")} ${esc(shortState(run))}</span>${target}</div>
    ${hasControl?`<div class="row">${pause ? btn("pause",icon("Pause",14)+"暂停","btn",disabled) :
      run.status==="paused"?btn("resume",icon("Play",14)+"继续","btn",disabled):""}
      ${btn("cancel",icon("Square",13)+"取消","btn",disabled)}</div>`:""}</div>`;
}
const labels = {missing:"缺测",not_tested:"未检测",conflict:"冲突",observed:"实测"};
function sourceLink(row,short=false) {
  return row.source_id ? btn("source",(short?"原表":"查看原表")+icon("ArrowUpRight",13),
    "link",`data-source="${esc(row.source_id)}" aria-label="查看${esc(scopeOf(row))}原表"`) : "无来源";
}
function tableView(rec) {
  const {view,artifact}=rec;
  const payload=artifact.payload;
  const data=view.result?.artifact.payload || payload;
  const count=view.result?.matched ?? payload.rows.length;
  const rows=view.result?data.rows:data.rows.slice(0,view.size);
  const pages=Math.max(1,Math.ceil(count/view.size));
  const multiple=payload.rows.length>1;
  const controls=multiple ? `<div class="filters">
    <select id="direction" aria-label="筛选方向">${["全部","上行","下行"].map(x=>option(x,x==="全部"?"上下行":x)).join("")}</select>
    <select id="sort" aria-label="明细排序">${option("station","按桩号") + option("asc","PCI 升序")+option("desc","PCI 降序")}</select></div>`:"";
  const rowHTML=rows.map(row=>{
    const number=row.state==="observed" && Number.isFinite(row.value);
    const reason=row.reason || labels[row.state] || "待核";
    return `<tr><td><b>${esc(row.direction)} ${esc(row.station)}</b><small>${esc(row.lane)}</small></td>
      <td class="score">${number ? esc(row.value) : "—"}</td>
      <td class="${number?"":"warn"}">${esc(number?"实测":reason)}</td>
      <td>${sourceLink(row,true)}</td></tr>`;
  }).join("");
  return `<section class="sheet">
    <div class="sheet-head between"><h3>${esc(payload.year)} 年 PCI 检测记录</h3>${controls}</div>
    <div class="metadata">${esc(workspace.project.name)} · ${esc(artifact.version)} · ${payload.valid} / ${payload.total} 个有效单元</div>
    <div class="table-scroll"><table><thead><tr><th>方向与桩号</th><th>PCI（分）</th><th>状态</th><th>来源</th></tr></thead>
    <tbody>${rowHTML || '<tr><td colspan="4">当前筛选范围没有匹配单元。</td></tr>'}</tbody></table></div>
    ${multiple ? `<div class="page-row between"><small>当前 ${count} 个单元</small><div class="row">
      ${btn("prev",icon("ChevronLeft",14),"tool",`aria-label="上一页" ${view.page===1?"disabled":""}`)}
      <span>${view.page} / ${pages}</span>${btn("next",icon("ChevronRight",14),"tool",`aria-label="下一页" ${view.page>=pages?"disabled":""}`)}
    </div></div>`:""}
    </section>`;
}
function sourceSummary(s) {
  return `<section class="source-summary">${icon("FileSpreadsheet",18)}
    <div><b>${esc(s.file)} · ${esc(s.sheet)} · ${esc(s.cell)}</b>
    <small>原单元格 ${esc(s.raw_value===""?"空白":s.raw_value)} · ${esc(s.transform)}</small></div></section>`;
}
function isTrace({run,source}) {
  return source && run.tools?.includes("B4") && run.tools.every(t=>t==="B4" || t==="F1");
}
function traceRow(s) {
  return `<section class="source-focus">
    <div class="source-pair">${icon("FileSpreadsheet",20)}<div><b>${esc(s.file)}</b>
      <small>${esc(s.sheet)} · 第 ${esc(s.row)} 行 · ${esc(s.column)} 列</small></div></div>
    <div class="source-grid"><div><small>方向与桩号</small><b>${esc(s.direction)} ${esc(s.station)}</b><small>${esc(s.lane)}</small></div>
      <div><small>原始值 · ${esc(s.cell)}</small><b>${esc(s.raw_value===""?"空白":s.raw_value)}</b></div></div>
    <p class="transform">${esc(s.transform)}</p></section>`;
}
function renderThread() {
  const ws=workspace,rec=current();
  if(!rec) { $("thread").innerHTML=emptyScreen();return; }
  const {run,artifact,source,invalid}=rec;
  const focused=isTrace(rec);
  const name=ws.project.units.find(u=>u.id===(focused?run.focus_unit_id || source.unit_id:run.unit_id));
  const scope=name?scopeOf(name):run.unit_id==="all"?"所有路段":"";
  let content="";
  if(artifact?.kind==="fact") content=focused ? traceRow(source)+(rec.expanded?tableView(rec):"") : tableView(rec);
  if(artifact?.kind==="assessment") {
    const summary=artifact.payload.summary;
    content=`<div class="assessment"><h3>${esc(artifact.title)}</h3>${summary===run.answer
      ? '<small>已核验的历史评估 · 只读</small>' : `<p>${esc(summary)}</p>`}</div>`;
  }
  const answer=invalid?"成果未通过核验，无法展示。":rec.loaded ? (run.answer || (terminal.has(run.status)?shortState(run):"")) : "";
  const links = !locked() && rec.loaded && !invalid ?
    `<div class="links">${artifact ? btn("open",icon("History",14)+"查看本轮成果","link"):""}
      ${btn("steps",icon("ListChecks",15)+"刚才做过哪些操作？","link")}</div>`:"";
  $("thread").innerHTML=`<div class="context"><span class="mobile-project">${esc(ws.project.name)} · </span>${locked()?icon("LockKeyhole",14)+"历史回看 · ":""}${esc(run.year)} 年 · ${esc(scope)} · ${esc(run.version)}</div>
    <div class="user"><p>${esc(run.question)}</p></div>
    <section class="reply">
      <div class="agent">${icon("brand")}<b>养护助手</b>${run.created_at?`<small>${clock(run.created_at)}</small>`:""}</div>
      ${progress(rec)}
      <p id="answer">${esc(answer)}</p>
      ${content}
      ${source && !focused ? sourceSummary(source) : ""}
      ${links}
    </section>`;
  if($("direction")) {
    $("direction").value=rec.view.direction;
    $("sort").value=rec.view.sort;
  }
}
function timeline(rec) {
  const steps=[], last=new Map();
  // Each new attempt starts at "running". Duplicate receipts update that attempt only.
  for (const event of rec.events) {
    const prior=last.get(event.step_id);
    const starts=prior==null || (event.state==="running" && steps[prior].state!=="running");
    const index=starts ? steps.length : prior;
    steps[index]=event;
    last.set(event.step_id,index);
  }
  return `<ol id="timeline">${steps.map(e=>{
    const glyph=({done:"Check",running:"Clock3",warning:"CircleAlert",failed:"CircleAlert",paused:"Pause",cancelled:"Square"})[e.state] || "CircleDashed";
    return `<li><details data-step="${esc(e.step_id)}-${e.seq}"><summary><i class="state-${esc(e.state)}">${icon(glyph,14)}</i>
      <span><b>${esc(e.title)}</b><small>${e.state==="running"?"进行中 · ":""}${esc(e.actor)}${e.tool?" · "+esc(e.tool):""}</small></span>${icon("ChevronDown",14)}</summary>
      <div class="step-note"><p>${esc(e.note)}</p><small>${clock(e.at)}${Number.isFinite(e.duration_ms)?" · "+esc(e.duration_ms)+" ms":""}</small></div></details></li>`;
  }).join("")}</ol>`;
}
function artifactCard(rec) {
  const a=rec.artifact;
  if(!a) return "";
  const detail=a.kind==="fact"?`${a.payload.year} 年 · ${a.payload.valid} / ${a.payload.total} 个有效单元`:"资料评估";
  return btn("locate",icon(a.kind==="fact"?"Table2":"ClipboardList",18)+
    `<span>${esc(a.title)}<small>${esc(detail)} · 已核验</small></span>`+icon("ChevronRight",14),"asset");
}
function renderInspector() {
  const ws=workspace,rec=current();
  const panel=$("detail-body"), scroll=panel.scrollTop;
  const opened=new Set([...panel.querySelectorAll("details[open]")].map(x=>x.dataset.step));
  $("turn").textContent=rec ? (locked()?"回看 · ":"")+(rec.invalid?"核验异常":shortState(rec.run)) : "";
  document.querySelectorAll("[data-tab]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.tab===ws.tab)));
  if (!rec) {
    panel.innerHTML=`<div class="empty-aside">${icon(ws.tab==="work"?"ListChecks":ws.tab==="results"?"Table2":"FileSearch",26)}
      <h3>${ws.tab==="work"?"还没有运行记录":ws.tab==="results"?"还没有成果":"还没有依据"}</h3>
      <p>${ws.tab==="work"?"发起查询后，可逐步核对执行者和回执。":ws.tab==="results"?"这里仅显示已核验的结果。":"查询检测记录后可定位到原表行列。"}</p></div>`;
    return;
  }
  const {run,artifact}=rec;
  const evidence=artifact?.kind==="fact" ? artifact.payload.rows.map(row=>
    btn("source",icon("FileSpreadsheet",17)+`<span>${esc(row.direction)} ${esc(row.station)}<small>${esc(row.lane)} · ${esc(artifact.payload.year)} 年</small></span>`+
      icon("ChevronRight",14),"asset",`data-source="${esc(row.source_id)}"`)).join(""):"";
  const asset=artifactCard(rec);
  const mode=run.origin==="fallback" ? "本地接续 · " : run.origin==="qwen" ? "Qwen · " : "";
  const summary=`<div class="run-summary between"><b>${rec.invalid ? "核验异常" : "任务"+esc(statuses[run.task_status] || shortState(run))}</b><small>${run.requests!=null?mode+"模型请求 "+esc(run.requests)+" 次":""}</small></div>`;
  const meta=rec.loaded ? `<details class="audit"><summary>记录信息 ${icon("ChevronDown",13)}</summary><dl>${[
    ["项目",ws.project.name+" · "+run.version],["任务",run.task_id],["修订",run.revision],
    ["轮次",run.turn_id],["运行",run.run_id],["成果",artifact?.id],
  ].filter(([,v])=>v!=null).map(([k,v])=>`<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl></details>`:"";
  if(ws.tab==="work") panel.innerHTML=summary+timeline(rec)+(asset ? '<h3 class="asset-title">本轮成果</h3>'+asset:"")+meta;
  if(ws.tab==="results") panel.innerHTML=(asset || '<p class="muted">本轮没有可展示的已核验成果。</p>')+meta;
  if(ws.tab==="evidence") panel.innerHTML=evidence || (rec.source?sourceSummary(rec.source):'<p class="muted">本轮没有可定位的原表记录。</p>');
  panel.querySelectorAll("details").forEach(d=>{if(opened.has(d.dataset.step)) d.open=true;});
  panel.scrollTop=scroll;
}

async function changeView(delta) {
  const ws=workspace,rec=current();
  if (!rec?.artifact || rec.artifact.kind!=="fact") return;
  const id=rec.artifact.id;
  const type=document.activeElement?.id;
  const view={...rec.view,...delta};
  const ticket=rec.queryTicket=(rec.queryTicket||0)+1;
  const {page,size,direction,sort}=view;
  warn("");
  try {
    const result=await request("/artifacts/"+pathPart(id),{project:ws.project.id,query:{page,size,direction,sort}});
    if (!active(ws) || current()!==rec || rec.queryTicket!==ticket) return;
    if (!validArtifact(result.artifact,rec.run,ws) || result.artifact.id!==id ||
        result.artifact.kind!=="fact" || result.page!==page || result.size!==size) {
      throw new ServiceError(409,"明细版本与本轮成果不一致。");
    }
    rec.view={...view,result};
    renderThread();
    if (type==="direction" || type==="sort") $(type)?.focus({preventScroll:true});
  } catch(error) {
    if (active(ws) && current()===rec && rec.queryTicket===ticket) {
      if (discardDenied(ws,error)) return;
      renderThread();
      warn(messageFor(error));
    }
  }
}
function modal(title,contents) {
  const d=$("modal");
  if(!d.open) modalTrigger=document.activeElement;
  $("modal-title").textContent=title;
  d.querySelector(".modal-body").innerHTML=contents;
  if(!d.open) d.showModal();
  d.querySelector(".modal-body").scrollTop=0;
}
function closeModal() {
  sourceTicket++;
  if ($("modal").open) $("modal").close();
  $("modal").querySelector(".modal-body").replaceChildren();
  attachFocus(modalTrigger);
}
function attachFocus(trigger) {
  if (trigger?.isConnected && trigger.getClientRects().length) trigger.focus({preventScroll:true});
}
function openPanel(which) {
  const d=$("drawer");
  drawerTrigger=document.activeElement;
  d.className=which;
  d.setAttribute("aria-label",which==="rail"?"项目与历史":"本轮详情");
  d.append($(which));
  d.showModal();
  d.querySelector(".close-panel").focus();
}
function closePanel() {
  const d=$("drawer"),panel=d.firstElementChild;
  if(!panel) return;
  if (d.open) d.close();
  if(panel.id==="rail") $("shell").prepend(panel);
  else $("shell").append(panel);
  attachFocus(drawerTrigger);
}
function closeOverlays() {
  if($("modal").open) closeModal();
  closePanel();
}
async function readSource(sourceId) {
  const rec=current(),ws=workspace;
  const a=rec?.artifact;
  if (!a || !sourceId) return;
  const ticket=++sourceTicket;
  modal("原表位置",'<p class="muted">正在核对单元格…</p>');
  try {
    const data=await request("/artifacts/"+pathPart(a.id)+"/sources/"+pathPart(sourceId),{project:ws.project.id});
    if(ticket!==sourceTicket || !active(ws) || rec!==current()) return;
    const s=data.source;
    if(!s || s.source_id!==sourceId || s.year!==a.payload.year ||
        !a.payload.rows.some(row=>row.source_id===sourceId && row.unit_id===s.unit_id)) {
      throw new ServiceError(409,"未能核对该条记录的来源。");
    }
    const trace=locked() ? "" : btn("trace","追溯原行"+icon("ArrowRight",14),"btn primary",`data-source="${esc(sourceId)}"`);
    modal("检测原表",`<p class="source-scope">${esc(ws.project.name)} · ${esc(a.version)} · ${esc(s.year)} 年</p>
      ${traceRow(s)}
      <details class="audit"><summary>文件校验值（SHA-256） ${icon("ChevronDown",13)}</summary><p>${esc(s.sha256)}</p></details>
      ${trace?`<div class="trace-footer"><small>作为新一轮查询记录</small>${trace}</div>`:""}`);
  } catch (error) {
    if (ticket===sourceTicket && active(ws) && rec===current() && !discardDenied(ws,error)) modal("原表位置",`<p>${esc(messageFor(error))}</p>`);
  }
}
function help() {
  modal("使用说明",`<div class="help">
    <h3>选择范围，再开始对话</h3><p>两个项目使用合成的沥青检测数据。切换项目后，范围、依据和历史分别读取。可在输入框下方更换路段与检测年。</p>
    <h3>查看原始记录</h3><p>点明细中的“原表”，可查看原值、列号和转换说明。需要保留新的查询回执时，选择“追溯原行”。</p>
    <h3>控制当前运行</h3><p>单独发送“暂停”或“先暂停”、“继续”或“恢复”、“取消”或“不要继续了”，可带句末标点。只控制当前轮，不新增问答。取消需等待执行端确认。</p>
    <h3>回看和恢复</h3><p>从最近对话打开旧轮次。仍在执行或已暂停时，可用该轮按钮控制。按“返回当前轮次”继续提问。断线时自动补读步骤。</p>
    <h3>只读范围</h3><p>支持查 PCI、原表和已有成果。只读查询不新增预测，不会改动项目。工作步骤只显示实际收到的回执。</p></div>`);
}
function onAction(button) {
  const key=button.dataset.action,src=button.dataset.source,ws=workspace;
  if (key==="close") return $("modal").open?closeModal():closePanel();
  if (key==="help") return help();
  if (key==="bootstrap") return bootstrap();
  if (key==="nav") return openPanel("rail");
  if (key==="details") {
    if (small.matches) return openPanel("inspector");
    $("shell").classList.toggle("collapsed");
    return;
  }
  if (!ws) return;
  switch (key) {
    case "refresh": return loadHistory(ws);
    case "retry": return submit(ws,unresolved.get(ws.project.id));
    case "reconnect":
      warn("");
      if(current()) return poll(ws,current());
      return loadHistory(ws);
    case "latest": return view(ws.latest);
    case "pause": case "resume": case "cancel": return control(key,button.dataset.controlRun);
    case "pick":
      ws.scopeRevision++;
      $("unit").value=button.dataset.unit;
      document.querySelectorAll("[data-unit]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.unit===$("unit").value)));
      return;
    case "source": return readSource(src);
    case "prev": case "next": return changeView({page:current().view.page+(key==="prev"?-1:1)});
    case "locate": {
      closePanel();
      const rec=current();
      if (rec && isTrace(rec) && !rec.expanded) {rec.expanded=true;renderThread();}
      const target=$("thread").querySelector(".sheet,.assessment");
      target?.scrollIntoView({block:"nearest"});
      target?.querySelector("button,select")?.focus({preventScroll:true});
      return;
    }
    case "example": return newRequest("ask",button.textContent.trim());
    case "trace": closeOverlays(); return newRequest(key,quick[key],src);
    case "fact": case "forecast": case "assessment": case "open": case "steps":
      return newRequest(key,quick[key]);
  }
}
document.addEventListener("click",e=>{
  const target=e.target.closest("button");
  if (!target || target.disabled) return;
  if(target.dataset.run) return view(target.dataset.run);
  if(target.dataset.tab) {
    if(!workspace) return;
    workspace.tab=target.dataset.tab;renderInspector();$("detail-body").scrollTop=0;
    return;
  }
  if(target.dataset.action) onAction(target);
});
document.addEventListener("change",e=>{
  const {id,value}=e.target;
  if(id==="project") return switchProject(config.projects.find(p=>p.id===value));
  if (id==="unit" || id==="year") workspace.scopeRevision++;
  if (id==="unit") document.querySelectorAll("[data-unit]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.unit===value)));
  if(id==="sort" || id==="direction") changeView({page:1,sort:$("sort").value,direction:$("direction").value});
});
$("compose").addEventListener("submit",e=>{
  e.preventDefault();
  const question=$("question").value.trim();
  const action=commands.get(question.replace(/[。！？.!?…]+$/u,""));
  if (action) return command(action);
  if(question) newRequest("ask",question);
});
$("question").addEventListener("input",controlsEnabled);
$("question").addEventListener("keydown",e=>{
  if(e.key==="Enter" && !e.shiftKey && !e.isComposing && e.keyCode!==229) {
    e.preventDefault();
    $("compose").requestSubmit();
  }
});
for (const d of [$("drawer"),$("modal")]) {
  const dismiss=d.id==="drawer"?closePanel:closeModal;
  d.addEventListener("cancel",e=>{ e.preventDefault();dismiss(); });
  d.addEventListener("click",e=>{
    if (e.target!==d) return;
    const r=d.getBoundingClientRect();
    if(e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom) dismiss();
  });
}
function adjustPanels() {
  if((!medium.matches && $("drawer").contains($("rail"))) ||
    (!small.matches && $("drawer").contains($("inspector")))) closePanel();
}
small.addEventListener("change",adjustPanels);
medium.addEventListener("change",adjustPanels);
bootstrap();
})();
