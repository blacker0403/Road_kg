import {$, el, box, button, field, label, title, sub, bold, row, muted, picker, format, timeline, pages} from "./view.js";
import {inventory, reviewSheet, issues, summary, sheetName} from "./review.js";
import {queryForm, result, facts, original, runs} from "./records.js";

let catalog, draft, selected, receipt, versions, pending, expiry, busy = false;
let inventoryOnly = false;
const draftPath = id => "/drafts/" + id;
const projectPath = id => "/projects/" + id + "/versions";
const currentVersion = () => projectPath(receipt.project_id) + "/" + receipt.version;
const base = d => d.base_version ? "基版 V" + d.base_version : "新建项目";
const selectedCount = d => d.sheets.filter(s => s.selected).length;

async function api(path, data) {
  const headers = path === "/bootstrap" ? {} : {"X-S03-Token":catalog.token};
  const options = {headers, cache:"no-store"};
  if (data !== undefined) {
    const file = data instanceof File;
    headers["Content-Type"] = file ? "application/octet-stream" : "application/json";
    Object.assign(options, {method:"POST", body:file ? data : JSON.stringify(data)});
  }
  const response = await fetch("/api/s03" + path, options);
  const body = await response.json();
  if (!response.ok) throw Object.assign(new Error(body.detail || "请求未完成，请重新读取。"), {status:response.status});
  return body;
}
async function refresh() {
  catalog = await api("/bootstrap");
  $("mode").textContent = catalog.mode === "qwen" ? "内网 Qwen · 本机存储" : "离线模式 · 本机存储";
}
function notify(message, retry) {
  $("notice").replaceChildren(message, ...(retry ? [button("重新读取", retry, "link")] : []));
}
function progress(text) {
  $("progress").textContent = text;
}
// Never leave an actionable form bound to a destination whose status is unknown.
function uncertain() {
  screen("等待重连", [], box("stack", title("请重读正式状态"),
    muted("上次操作的结果尚未核实，重连后将读取本机记录。")), [],
    [button("重读正式状态", reconnect, "primary")]);
  notify("暂时无法确认本次操作结果。");
}

function restoreFocus(active, previousSheet) {
  if ($("source").open) return;
  if (active?.isConnected && active !== document.body) {
    active.focus({preventScroll:true});
    return;
  }
  const label = active?.getAttribute("aria-label");
  if (previousSheet && previousSheet === selected && label) {
    const field = [...$("body").querySelectorAll(".review :enabled[aria-label]")]
      .find(node => node.tagName === active.tagName && node.getAttribute("aria-label") === label);
    if (field) {
      field.focus({preventScroll:true});
      field.scrollIntoView({block:"nearest", inline:"nearest"});
      return;
    }
  }
  $("body").focus({preventScroll:true});
}

// A single outstanding action owns the view. A refresh only reads persisted state.
async function run(message, action, recoverDraft = false) {
  if (busy) return;
  busy = true;
  closePanel();
  const active = document.activeElement, previousSheet = selected;
  const priorReceipt = draft?.status === "published" ? draft.draft_id : null;
  const controls = document.querySelectorAll("#shell :is(button,input,select):enabled");
  controls.forEach(control => {control.disabled = true;});
  $("shell").inert = true;
  $("notice").replaceChildren();
  progress(message);
  try {
    await action();
  } catch (err) {
    const cause = err.status ? err.message : "连接中断或响应异常。";
    if (recoverDraft && draft) {
      try {
        await reopen(draft.draft_id);
        if (draft.status === "published") {
          if (draft.draft_id === priorReceipt) {
            notify(cause + " 未能读取恢复草稿。当前显示原版本回执，请从导入页核对未完成的草稿。");
          }
          return;
        }
        notify(cause + (draft.status === "active" ? " 草稿尚未入库，请修正后重新预检。" : ""));
        return;
      } catch {
        uncertain();
        return;
      }
    }
    if (recoverDraft && !err.status) uncertain();
    else notify(cause, reconnect);
  } finally {
    progress("");
    busy = false;
    $("shell").inert = false;
    controls.forEach(control => {if (control.isConnected) control.disabled = false;});
    restoreFocus(active, previousSheet);
  }
}

const drawer = $("drawer");
function closePanel() {
  if (drawer.open) drawer.close();
  if (drawer.contains($("rail"))) $("shell").prepend($("rail"));
  if (drawer.contains($("inspector"))) $("shell").append($("inspector"));
}
function panel(id) {
  drawer.append($(id));
  drawer.showModal();
}
$("left").onclick = () => panel("rail");
$("right").onclick = () => panel("inspector");
$("close").onclick = closePanel;
drawer.addEventListener("close", closePanel);
matchMedia("(min-width: 1061px)").addEventListener("change", closePanel);

function screen(stage, nav, content, details, actions = []) {
  closePanel();
  clearTimeout(expiry);
  $("stage").textContent = stage;
  $("nav").replaceChildren(...nav);
  $("body").replaceChildren(content);
  $("scroll").scrollTop = 0;
  $("details").oninput = null;
  $("details").replaceChildren(...details.filter(Boolean));
  $("actions").replaceChildren(...actions.filter(Boolean));
  if (!busy) $("body").focus({preventScroll:true});
  $("notice").replaceChildren();
}
function reset() {
  draft = selected = receipt = versions = pending = null;
  history.replaceState(null, "");
}
function home() {
  run("读取项目目录…", async () => {await refresh(); landing();});
}
const back = () => button("返回导入页", home, "flat");
const projectButton = p => button([bold(p.name), muted("正式版 V" + p.head + "　" + p.project_id.slice(0, 8))],
  () => run("读取已发布版本…", () => reopenVersion(p.project_id, p.head)), "nav-item");

function uploadControl(first = false) {
  const input = field("选择原始检测表", {type:"file", multiple:true, accept:".xlsx,.csv", className:"visually-hidden",
    onchange:e => upload([...e.target.files])});
  return el("label", {className:first ? "upload" : "file-link"}, input,
    first && el("span", {className:"sheet-icon","aria-hidden":"true"}, "↑"),
    bold(first ? "选择原始检测表" : "添加原件"), first && muted("可多选 XLSX、UTF-8 CSV　每份最多 100 MiB"));
}
function switchMode() {
  return el("label", {}, field("只盘点", {type:"checkbox", checked:inventoryOnly,
    onchange:e => {inventoryOnly = e.target.checked;}}), "只盘点");
}
function landing(project = "") {
  reset();
  const name = field("项目名称", {id:"name", maxLength:120, placeholder:"输入项目名称",
    value:"沥青检测 " + new Date().toLocaleDateString("sv-SE")});
  const options = {"":"新建项目"};
  for (const p of catalog.projects) options[p.project_id] = "追加至 " + p.name + "　V" + p.head + "　" + p.project_id.slice(0,8);
  const pickerNode = picker("导入到", options, project, e => {name.parentElement.hidden = !!e.target.value;});
  pickerNode.id = "destination";
  const nameLabel = label("项目名称", name);
  nameLabel.hidden = !!project;
  screen("导入",
    [sub("正式项目"), ...catalog.projects.map(projectButton), !catalog.projects.length && muted("尚无已发布项目。"),
      sub("未完成的草稿"), ...catalog.drafts.map(d => button([bold(d.name), muted("继续核对　" + d.draft_id.slice(0,8))],
        () => run("读取草稿…", () => reopen(d.draft_id)), "nav-item")),
      !catalog.drafts.length && muted("暂无草稿。")].filter(Boolean),
    box("landing", title(project ? "追加检测资料" : "合并沥青检测表"), muted("先核对原表和字段，确认后才会写入正式项目。"),
      box("destination", label("导入到", pickerNode), nameLabel), uploadControl(true),
      box("between", bold("默认由 Agent 分析字段"), switchMode()),
      muted(catalog.mode === "offline" ? "当前使用本机规则，可手动修改映射。" : "只发送受控字段提示和类型，原件保存在本机。")),
    [timeline([]), box("help", sub("导入前核对"), el("p", {}, "同一项目可合并多个年度、方向和车道。"),
      el("p", {}, "请保留原始桩号、检测期和材质。非沥青行会排除，未知材质可补充依据。"))]);
}

function adopt(data) {
  draft = data;
  history.replaceState({draftId:draft.draft_id}, "");
}
function post(action, data = {}) {
  return api(draftPath(draft.draft_id) + "/" + action, {revision:draft.revision, ...data});
}
function upload(files) {
  if (!files.length) return;
  const bad = files.find(f => !/\.(csv|xlsx)$/i.test(f.name) || f.size > 100 * 1024 ** 2 || !f.size);
  if (bad) return notify(bad.name + " 无法读取。请选择不超过 100 MiB 的非空 XLSX 或 UTF-8 CSV。");
  const project = $("destination")?.value, name = $("name")?.value.trim();
  if (!draft && !project && !name) return notify("请填写项目名称后重新选择原件。");
  run("创建导入草稿…", async () => {
    if (!draft) adopt(await api("/drafts", project ? {project_id:project} : {name}));
    for (const [i,file] of files.entries()) {
      progress("盘点 " + (i + 1) + " / " + files.length + "　" + file.name);
      const params = new URLSearchParams({revision:draft.revision, name:file.name});
      adopt(await api(draftPath(draft.draft_id) + "/files?" + params, file));
    }
    if (!inventoryOnly) {
      progress("Agent 正在分析字段…");
      adopt(await post("analyze"));
    }
    showReview();
  }, true);
}
function selectSheet(sheet) {
  selected = sheet.id;
  showReview();
}
function edit(sheet, edits, batch = false) {
  run("保存人工决定…", async () => {
    const offset = $("scroll").scrollTop;
    const tableOffset = document.querySelector("#body .table")?.scrollLeft;
    const stay = selected === sheet.id && !draft.preview;
    adopt(await post("edit", {sheet_id:sheet.id, edits, batch}));
    selectSheet(sheet);
    if (stay) {
      $("scroll").scrollTop = offset;
      const table = document.querySelector("#body .table");
      if (table) table.scrollLeft = tableOffset || 0;
    }
  }, true);
}
const cancel = () => button("取消导入", () => run("取消草稿…", async () => {
  adopt(await post("cancel"));
  await reopen(draft.draft_id);
}, true), "flat");
function draftNav() {
  return [back(), title(draft.name), muted(base(draft) + "　草稿 " + draft.draft_id.slice(0,8)),
    sub(draft.files.length + " 份原件，采用 " + selectedCount(draft) + " / " + draft.sheets.length + " 张表"),
    ...inventory(draft, selected, selectSheet)];
}
function showReview() {
  const d = draft, s = d.sheets.find(s => s.id === selected) || d.sheets.find(s => s.selectable) || d.sheets[0];
  selected = s?.id;
  const analyze = () => run("Agent 正在分析字段…", async () => {adopt(await post("analyze")); showReview();}, true);
  const hints = d.sheets.filter(s => s.selectable && !s.selected);
  screen("字段复核", draftNav(), box("stack",
    box("between", row(uploadControl(), switchMode()), s && button("重新分析", analyze, "flat")),
    muted("每份最多 100 MiB　已选 " + selectedCount(d) + " / " + d.sheets.length + " 张表"),
    d.analysis_pending && box("hint", "上次分析尚未结束，可手动修改或重新读取草稿。"),
    s ? reviewSheet(d, s, catalog, edit) : title("请添加原始检测表")),
    [hints.length && box("issues", title("未采用的明细（" + hints.length + "）"),
      hints.map(s => button("核对 " + sheetName(s), () => selectSheet(s), "link"))),
    d.analysis && muted("本轮分析调用模型 " + d.analysis.model_calls + " 次"),
    timeline(d.events, d.files, d.sheets)],
    [cancel(), button("全量预检", preview, "primary", {disabled:!selectedCount(d)})]);
}

async function preflight() {
  adopt(await post("preview"));
  showPreview();
}
function preview() {
  run("正在逐行核对所有已选原件…", preflight, true);
}
function previewPage(page) {
  run("读取预检明细…", async () => {
    const d = await api(draftPath(draft.draft_id) + "?page=" + page);
    if (d.revision !== draft.revision) return reopen(draft.draft_id);
    adopt({...d, confirmation:draft.confirmation});
    showPreview();
  }, true);
}
function showPreview() {
  const d = draft, v = d.preview, restore = d.restore_version;
  const ready = d.confirmation && v.can_confirm && Date.now() < d.expires_at * 1000;
  const go = pages(v, Math.max(v.fact_count, v.issue_count), previewPage);
  const actions = [cancel(), !restore && button("返回复核", showReview),
    ready ? button(restore ? "确认恢复" : "确认入库", confirmDraft, "primary") : button("全量预检", preview, "primary")];
  screen(restore ? "恢复预检" : "全量预检", restore ? [back(), title(d.name)] : draftNav(),
    box("stack", title(restore ? "恢复 V" + restore + " 的资料" : "核对入库范围"),
      bold(d.name + "　" + base(d) + "　" + d.project_id.slice(0,8)),
      muted(restore ? "确认后另建版本，既有版本仍可查阅。" : "采用 " + selectedCount(d) + " 张表。未采用的工作表不贡献实测。"),
      summary(v), !ready && box("hint", v.reason || "请重新预检后再确认。"),
      sub("预检记录（" + v.fact_count + "）"), facts(v.facts, catalog.fields), go),
    [issues(v, d, edit, selectSheet), pages(v, Math.max(v.fact_count,v.issue_count), previewPage),
      timeline(d.events, d.files, d.sheets)], actions);
  if (ready) {
    const invalidate = () => {
      if (d !== draft || !d.confirmation) return;
      d.confirmation = null;
      $("actions").replaceChildren(cancel(), ...(!restore ? [button("返回复核", showReview)] : []),
        button("全量预检", preview, "primary"));
    };
    $("details").oninput = () => {
      invalidate();
      notify("材质依据尚未保存。请先确认沥青，再重新预检。");
    };
    expiry = setTimeout(() => {
      if (!busy && d === draft && d.confirmation) {
        invalidate();
        notify("确认已过期，请重新预检。");
      }
    }, d.expires_at * 1000 - Date.now() + 10);
  }
}
function confirmDraft() {
  const d = draft;
  if (!d.confirmation || Date.now() >= d.expires_at * 1000) return showPreview();
  pending ??= {project_id:d.project_id, request_id:crypto.randomUUID(), confirmation:d.confirmation};
  run("正在核对确认并读取回执…", async () => {
    await api(draftPath(d.draft_id) + "/confirm", pending);
    await reopen(d.draft_id);
  }, true);
}

async function reopen(id) {
  await refresh();
  const d = await api(draftPath(id));
  reset();
  adopt(d);
  if (d.status === "published") {
    const r = await api(draftPath(id) + "/receipt");
    return published(r);
  }
  if (d.status === "cancelled") {
    const head = catalog.projects.find(p => p.project_id === d.project_id)?.head;
    screen("已取消", [back(), title(d.name)], box("landing", title("导入已取消"),
      muted(head ? "本次未入库。当前正式版 V" + head : "本次未创建正式项目。"), button("继续导入", home, "primary")),
    [timeline(d.events,d.files,d.sheets)]);
  } else if (d.preview) showPreview();
  else if (d.restore_version) screen("恢复草稿", [back(), title(d.name)], title("待恢复 V" + d.restore_version),
    [timeline(d.events)], [cancel(), button("全量预检", preview, "primary")]);
  else showReview();
}
function reconnect() {
  run("重读本机状态…", async () => {
    const id = history.state?.draftId;
    if (id && /^[a-f0-9]{32}$/.test(id)) {
      try {return await reopen(id);} catch (e) {
        if (e.status !== 404) throw e;
        landing();
        notify("此服务没有上次的草稿，请核对项目目录。");
        return;
      }
    }
    await refresh();
    landing();
  });
}

function versionNav() {
  return [back(), title(receipt.name), muted("正式资料　" + receipt.project_id.slice(0,8)), sub("版本历史"),
    ...versions.map(v => button("查看版本 " + v.version,
      () => run("读取版本…", () => reopenVersion(v.project_id, v.version)), "nav-item",
      {"aria-current":v.version === receipt.version ? "true" : "false"})),
    sub("项目操作"), button("追加资料", () => landing(receipt.project_id), "nav-item"),
    button("查询历史", () => showRuns(), "nav-item")];
}
async function reopenVersion(project, version) {
  const data = await api(projectPath(project));
  const match = data.versions.find(r => r.version === version);
  if (!match) throw Object.assign(new Error("未找到所选版本，请重读目录。"), {status:404});
  await reopen(match.draft_id);
}
function versionHeading() {
  return bold(receipt.name + "　V" + receipt.version + "　" + receipt.project_id.slice(0,8));
}
const receiptButton = () => button("查看回执", showReceipt);
async function published(r) {
  const list = await api(projectPath(r.project_id));
  receipt = r;
  versions = list.versions;
  showReceipt();
}
function showReceipt() {
  const r = receipt;
  screen("已发布", versionNav(), box("stack", title("入库回执"), versionHeading(),
    muted([base(r), r.restore_version && "恢复自 V" + r.restore_version, format(r.time)].filter(Boolean).join("　")),
    summary(r), row(button("查询本版实测", () => query({}), "primary"), button("版本明细", () => detail(1)),
      r.version < versions[0].version && button("恢复此版", restore)),
    queryForm(query), muted("回执编号　" + r.draft_id)), [timeline(draft.events,draft.files,draft.sheets)]);
}
function restore() {
  run("读取原版并核对恢复差异…", async () => {
    adopt(await api("/drafts", {project_id:receipt.project_id, restore_version:receipt.version}));
    await preflight();
  }, true);
}
function detail(page) {
  run("核对版本原件…", async () => {
    const v = await api(currentVersion() + "?page=" + page);
    const pagination = () => pages(v, Math.max(v.fact_count, v.issue_count), detail);
    screen("版本明细", versionNav(), box("stack", versionHeading(), summary(v),
      sub("原件"), v.files.map(f => muted(f.name + "　" + f.sha256)),
      sub("记录（" + v.fact_count + "）"), facts(v.facts, catalog.fields, source, query), pagination()),
    [issues(v), pagination(), timeline(draft.events,draft.files,draft.sheets)], [receiptButton()]);
  });
}
function source(id) {
  run("核对原件摘要与原行…", async () => {
    const data = await api(currentVersion() + "/sources/" + id);
    if (data.verified) original(data, catalog.fields);
  });
}
function showRuns(page = 1) {
  run("读取本版查询历史…", async () => {
    const history = await api(currentVersion() + "/history?page=" + page);
    screen("历史", versionNav(), box("stack", versionHeading(), runs(history, replay),
      pages(history, history.total, showRuns)), [timeline([])], [receiptButton()]);
  });
}
function replay(id, page = 1) {
  run("重新核验原成果与出处…", async () => showQuery(await api(currentVersion() + "/history/" + id + "?page=" + page)));
}
function query(params) {
  run("核对本版实测与原格…", async () => showQuery(await api(currentVersion() + "/query", params)));
}
function showQuery(q) {
  screen("实测查询", versionNav(), box("stack", versionHeading(), result(q), queryForm(query, q.scope, q.run_id),
    facts(q.rows, catalog.fields, source, query), pages(q, q.total, page => replay(q.run_id, page))),
  [box("run-meta", title(q.original_execution ? "本次回看" : "本次查询"),
    muted(q.actions.join("、") + "　模型调用 " + q.model_calls + " 次"),
    q.original_execution && muted("下列步骤来自原成果。")), timeline(q.steps)], [receiptButton()]);
}
reconnect();
