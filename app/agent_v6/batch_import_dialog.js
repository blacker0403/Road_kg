import { request, deleteRequest, gradeSummary, highwayGradeEditor } from "./project_dialogs.js";

const endpoint = "projects/batch_import/";
const formats = /\.(xlsx|csv|parquet|zip)$/i;
const count = n => Number(n).toLocaleString("zh-CN");
const needsYear = item => item.role === "inspection" &&
  !Object.values(item.mapping).some(v => v === "as_of_year" || v.includes("@"));

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(text, fn, className = "action-button secondary compact") {
  const b = el("button", text, className);
  b.type = "button";
  b.addEventListener("click", fn);
  return b;
}

function select(entries, value, label) {
  const s = el("select");
  s.setAttribute("aria-label", label);
  for (const [key, text] of entries) {
    const option = el("option", text);
    option.value = key;
    s.append(option);
  }
  s.value = value;
  return s;
}

function field(title, input) {
  const label = el("label", null, "field");
  label.append(el("span", title), input);
  return label;
}

async function droppedFiles(transfer) {
  const files = [];
  async function visit(entry, prefix = "") {
    if (entry.isFile) {
      const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
      files.push({ file, path: prefix + file.name });
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      while (true) {
        const group = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
        if (!group.length) break;
        for (const child of group) await visit(child, prefix + entry.name + "/");
      }
    }
  }
  // Capture entries before the browser revokes access at the end of the drop event.
  const entries = Array.from(transfer.items || [], item => item.webkitGetAsEntry?.()).filter(Boolean);
  if (!entries.length) return Array.from(transfer.files, file => ({ file, path: file.webkitRelativePath || file.name }));
  for (const entry of entries) await visit(entry);
  return files;
}

function problems(item) {
  if (item.role === "skip") return [];
  const targets = Object.values(item.mapping);
  const keys = new Set(targets.map(t => t.split("@")[0]));
  const errors = [];
  if (new Set(targets).size !== targets.length) errors.push("多个原始列对应同一字段");
  if (!keys.has("route_id")) errors.push("缺路线编码");
  if (!(item.role === "inspection" && keys.has("segment_id")) && !(keys.has("start_m") && keys.has("end_m"))) {
    errors.push(item.role === "inspection" ? "缺单元编号或起止桩号" : "缺起止桩号");
  }
  if (item.role === "inspection") {
    if (!keys.has("pci_standard_t")) errors.push("缺标准 PCI");
    if (needsYear(item) && !/^(19|20)\d{2}$/.test(item.year)) errors.push("请填写四位检测年份");
  }
  const year = { distress_detail: "evaluation_year", maintenance_history: "reported_year",
    environment: "observation_year", traffic: "traffic_year" }[item.role];
  if (year && !keys.has(year)) errors.push("缺年份列");
  if (item.role === "traffic" && !["natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day",
    "measured_cumulative_esal"].some(key => keys.has(key))) errors.push("缺交通量或实测轴载次数");
  if (item.role === "distress_detail") {
    if (!keys.has("measured_value")) errors.push("缺实测值");
    if (!keys.has("distress_name_cn") && !keys.has("distress_code") &&
        !targets.some(v => v.startsWith("measured_value@"))) errors.push("缺病害名称或编码");
  }
  return errors;
}

function draft(item) {
  return { ...item, selected: item.recommended, year: String(item.suggested_year ?? ""),
    mapping: Object.assign(Object.create(null), item.mapping),
    unit_hints: Object.assign(Object.create(null), item.unit_hints), original: { ...item.mapping } };
}

function editFields(item, options, peers, changed, sync) {
  const box = el("div", null, "batch-editor");
  if (peers.length) box.append(button(`同步字段与单位到其余 ${peers.length} 份同表头表格`, sync));
  for (const note of item.ambiguities || []) box.append(el("p", note, "muted"));
  const choices = new Map(options.map(opt => [opt.key, opt.label]));
  for (const [col, value] of Object.entries(item.original)) {
    if (!choices.has(value)) {
      const [key, suffix] = value.split("@");
      const base = choices.get(key);
      choices.set(value, base && /^\d{4}$/.test(suffix) ? base + "（" + suffix + " 年）" : col);
    }
  }
  const sectionBlocks = [["", "主段 / 通用"], ["1", "分段一"], ["2", "分段二"], ["3", "分段三"], ["4", "分段四"], ["5", "分段五"]];
  for (const col of item.columns) {
    const isSection = item.role === "section";
    const row = el("div", null, isSection ? "batch-mapping batch-mapping-section" : "batch-mapping");
    const rawTarget = item.mapping[col] || "";
    const [baseKey, blockVal] = isSection ? rawTarget.split("@") : [rawTarget, ""];
    const target = select([["", "不导入此列"], ...choices], isSection ? baseKey : rawTarget, col + " 对应字段");
    const unit = select([["", "自动判断"], ["m", "米"], ["km", "千米"], ["K+m", "桩号 K+m"]],
      item.unit_hints[col] || "", col + " 单位");
    const block = isSection ? select(sectionBlocks, blockVal || "", col + " 所属分段") : null;
    const syncMapping = () => {
      if (!target.value) delete item.mapping[col];
      else if (isSection && block.value) item.mapping[col] = target.value + "@" + block.value;
      else item.mapping[col] = target.value;
    };
    const updateUnit = () => {
      const unitChoices = ["start_m", "end_m", ...(item.role === "inspection" ? ["segment_length_m"] : [])];
      unit.hidden = !unitChoices.includes(target.value.split("@")[0]);
      if (unit.hidden || !unit.value) delete item.unit_hints[col];
      else item.unit_hints[col] = unit.value;
      if (block) block.hidden = !target.value;
    };
    updateUnit();
    target.addEventListener("change", () => {
      syncMapping();
      updateUnit();
      changed();
    });
    if (block) block.addEventListener("change", () => { syncMapping(); changed(); });
    unit.addEventListener("change", () => { updateUnit(); changed(); });
    row.append(el("span", col), target, ...(block ? [block, unit] : [unit]));
    box.append(row);
  }
  return box;
}

export function openBatchImportDialog(dialog, onDone) {
  const content = dialog.querySelector("#onboard-content");
  dialog.classList.add("drawer-batch-import");
  const head = el("div", null, "dialog-head");
  const title = el("h2", "导入新项目");
  title.id = "onboard-title";
  const close = button("×", () => dialog.close(), "icon-button");
  close.setAttribute("aria-label", "关闭对话框");
  head.append(title, close);
  const steps = el("ol", null, "batch-steps");
  const marks = ["选择资料", "核对工作表", "预检与创建"].map((text, i) => el("li", `${i + 1}　${text}`));
  steps.append(...marks);
  const fields = el("fieldset", null, "batch-body");
  const identity = el("div", null, "batch-identity");
  const name = el("input");
  name.placeholder = "例如 云罗高速历年检测";
  name.maxLength = 96;
  const purpose = select([["assessment", "路况分析"], ["portfolio", "项目库"]], "assessment", "项目用途");
  identity.append(field("项目名称", name), field("项目用途", purpose));
  const choose = el("section", null, "batch-choose");
  const zone = el("div", null, "batch-drop");
  const queue = el("div", null, "batch-queue");
  const review = el("section", null, "batch-review");
  const tiles = el("div", null, "batch-tiles");
  const filters = el("div", null, "batch-bar");
  const quick = el("div", null, "batch-bar");
  const cards = el("div", null, "batch-cards");
  const notices = el("div");
  const preview = el("section", null, "batch-preview");
  const progress = el("progress");
  progress.setAttribute("aria-label", "本批上传进度");
  const status = el("p", "", "batch-status");
  status.setAttribute("role", "status");
  const error = el("p", "", "form-error");
  error.setAttribute("role", "alert");
  const actions = el("div", null, "dialog-actions");
  const cancel = button("取消", () => dialog.close());
  const upload = button("上传并识别", () => run(stage), "action-button");
  const check = button("试算预检", () => run(precheck), "action-button");
  const create = button("一键创建项目", () => run(commit, true), "action-button");
  const back = button("返回核对", () => show(2));
  actions.append(cancel, back, upload, check, create);
  const grades = highwayGradeEditor(invalidate);
  review.append(tiles, filters, quick, grades.element, cards, notices);
  choose.append(zone, queue);
  fields.append(identity, choose, review, preview);
  content.replaceChildren(head, steps, fields, progress, status, error, actions);

  let token = "", pending = [], ignored = 0, items = [], skipped = [], roles = {}, options = {};
  let step = 1, filter = "全部", busy = false, publishing = false, closed = false, checked = false;
  let stagedCount = 0, stagedBytes = 0;
  const maxFiles = 500, mb = 1024 ** 2;
  function capacity() {
    const excess = stagedCount + pending.length - maxFiles;
    if (excess > 0) return `本批最多 ${maxFiles} 份，已超出 ${excess} 份。请移除超额文件，或另批追加。`;
    if (pending.some(e => e.file.size > 100 * mb)) return "单个文件超过 100 MB，请移除后再上传。";
    if (pending.reduce((n, e) => n + e.file.size, stagedBytes) > 250 * mb)
      return "本批超过 250 MB，请分批追加。已识别的工作表会保留。";
    return "";
  }
  const selected = () => items.filter(i => i.selected && i.role !== "skip");
  const removeBatch = id => deleteRequest(endpoint + encodeURIComponent(id));
  const preventCancel = event => { if (publishing) event.preventDefault(); };
  dialog.addEventListener("cancel", preventCancel);
  dialog.addEventListener("close", () => {
    closed = true;
    dialog.removeEventListener("cancel", preventCancel);
    dialog.classList.remove("drawer-batch-import");
    if (token) removeBatch(token).catch(() => {});
  }, { once: true });

  function update() {
    marks.forEach((mark, i) => mark.setAttribute("aria-current", i + 1 === step ? "step" : "false"));
    choose.hidden = upload.hidden = step !== 1;
    review.hidden = check.hidden = step === 1;
    back.hidden = step !== 1 || !items.length;
    preview.hidden = !checked;
    create.hidden = step === 1;
    create.disabled = busy || !checked;
    check.disabled = busy || !selected().some(i => i.role === "inspection");
    check.className = checked ? "action-button secondary" : "action-button";
    upload.disabled = busy || !pending.length || Boolean(capacity());
    close.disabled = cancel.disabled = publishing;
    back.disabled = fields.disabled = busy;
  }

  function invalidate() {
    checked = false;
    if (step === 3) step = 2;
    status.textContent = error.textContent = "";
    preview.replaceChildren();
    update();
  }
  name.addEventListener("input", invalidate);
  purpose.addEventListener("change", invalidate);

  async function run(fn, final = false) {
    if (busy || closed) return;
    busy = true;
    publishing = final;
    error.textContent = status.textContent = "";
    update();
    try {
      await fn();
    } catch (e) {
      status.textContent = "";
      error.textContent = e instanceof TypeError ? "未能完成操作，请检查本地服务或文件读取权限。" : e.message;
      error.scrollIntoView?.({ block: "nearest" });
    } finally {
      busy = publishing = false;
      progress.hidden = true;
      update();
    }
  }

  function show(next) {
    step = next;
    if (step !== 3) invalidate();
    if (step === 1) renderQueue();
    else renderReview();
    dialog.scrollTop = 0;
  }

  function enqueue(files) {
    for (const entry of files) {
      const { file, path } = entry;
      if (path.split("/").some(p => p.startsWith(".") || p.startsWith("~$") || p === "__MACOSX")) continue;
      if (!formats.test(file.name)) { ignored++; continue; }
      if (!name.value && !pending.length && !items.length) name.value = (path.includes("/") ? path.split("/")[0] :
        file.name.replace(/\.[^.]+$/, "")).slice(0, 96);
      pending.push(entry);
    }
    invalidate();
    renderQueue();
  }

  function picker(text, directory) {
    const input = el("input");
    input.type = "file";
    input.multiple = input.hidden = true;
    if (directory) input.setAttribute("webkitdirectory", "");
    else input.accept = ".xlsx,.csv,.parquet,.zip";
    input.addEventListener("change", () => {
      enqueue(Array.from(input.files, file => ({ file, path: file.webkitRelativePath || file.name })));
      input.value = "";
    });
    zone.append(input, button(text, () => input.click(), directory ? "action-button secondary" : "action-button"));
  }
  zone.append(el("strong", "将表格、文件夹或压缩包拖到这里"),
    el("p", "可多次添加。支持 Excel（.xlsx）、CSV、Parquet 和 ZIP。", "muted"));
  picker("选择多个表格", false);
  picker("选择整个文件夹", true);
  zone.append(el("p", "每批最多 500 份表格，单份不超过 100 MB，整批解压后不超过 250 MB。压缩包内的份数和大小在解压时复核。", "muted"));
  zone.addEventListener("dragover", e => { e.preventDefault(); zone.classList.add("is-over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("is-over"));
  zone.addEventListener("drop", e => {
    e.preventDefault();
    zone.classList.remove("is-over");
    run(async () => { status.textContent = "正在读取文件夹…"; enqueue(await droppedFiles(e.dataTransfer)); });
  });

  function renderQueue() {
    queue.replaceChildren();
    if (items.length) queue.append(el("p", `已保留 ${items.length} 张工作表及其核对结果。${pending.length ? "可继续上传剩余文件。" : ""}`, "muted"));
    if (ignored) queue.append(el("p", `已过滤 ${ignored} 份非表格文件，可在建项后通过「项目补充资料」登记。`, "muted"));
    if (pending.length) {
      const limit = capacity();
      if (limit) queue.append(el("p", limit, "form-error"));
      const labels = pending.map(({ path, file }) => [path, file.size, file.lastModified].join("|"));
      const suspected = labels.length - new Set(labels).size;
      if (suspected) queue.append(el("p", `疑似重复 ${suspected} 份。上传后按文件内容去重，同名不同内容分别保留。`, "muted"));
      const bar = el("div", null, "batch-bar");
      bar.append(el("strong", `待上传 ${pending.length} 份`), button("清空", () => {
        pending = []; ignored = 0; renderQueue();
      }));
      const list = el("ul", null, "batch-files");
      pending.forEach(({ file, path }, i) => {
        const li = el("li");
        li.append(el("span", path), el("span", (file.size / 1048576).toFixed(2) + " MB", "muted"),
          button("移除", () => { pending.splice(i, 1); renderQueue(); }, "text-button"));
        list.append(li);
      });
      queue.append(bar, list);
    }
    update();
  }

  async function stage() {
    if (capacity()) throw new Error(capacity());
    if (!name.value.trim()) throw new Error("请填写项目名称。");
    const total = pending.length;
    progress.hidden = false;
    progress.max = total;
    progress.value = 0;
    while (pending.length && !closed) {
      const chunk = [];
      let size = 0;
      for (const entry of pending) {
        if (chunk.length === 8 || (chunk.length && size + entry.file.size > 40 * 1048576)) break;
        chunk.push(entry);
        size += entry.file.size;
      }
      const data = new FormData();
      for (const entry of chunk) data.append("files", entry.file);
      data.append("relative_paths", JSON.stringify(chunk.map(e => e.path)));
      if (token) data.append("batch_token", token);
      status.textContent = `正在上传并识别第 ${progress.value + 1} 至 ${progress.value + chunk.length} 份，共 ${total} 份…`;
      const result = await request(endpoint + "stage", data);
      if (closed || !dialog.open) { await removeBatch(result.batch_token); return; }
      token = result.batch_token;
      stagedCount = result.staged_count ?? stagedCount + chunk.length;
      stagedBytes = result.staged_bytes ?? stagedBytes + size;
      roles = result.roles;
      options = result.role_field_options;
      items.push(...result.items.map(draft));
      skipped.push(...result.skipped_files);
      pending.splice(0, chunk.length);
      progress.value = total - pending.length;
      renderQueue();
    }
    filter = "全部";
    show(2);
  }

  function summarize() {
    const picked = selected();
    grades.sync(picked.flatMap(item => item.highway_grades || []));
    const primary = picked.filter(i => i.role === "inspection").length;
    const other = items.filter(i => i.role === "skip" || problems(i).length).length;
    const rows = picked.reduce((sum, i) => sum + i.row_count, 0);
    tiles.replaceChildren();
    for (const [title, value] of [["主检测表", primary], ["关联附表", picked.length - primary],
      ["待核对或跳过", other], ["预计纳入行数", rows]]) {
      const metric = el("div");
      metric.append(el("span", title), el("strong", count(value)));
      tiles.append(metric);
    }
    update();
  }

  function card(item) {
    const box = el("article", null, "batch-sheet");
    const line = el("div", null, "batch-line");
    const include = el("input");
    include.type = "checkbox";
    include.checked = item.selected;
    include.disabled = item.role === "skip";
    include.setAttribute("aria-label", "纳入 " + item.filename + " " + (item.sheet_name || ""));
    const description = el("div", null, "batch-source");
    const sameName = items.some(other => other.file_id !== item.file_id && other.filename === item.filename);
    const filename = el("strong", sameName ? item.relative_path : item.filename);
    filename.title = item.relative_path;
    description.append(filename, el("span", item.sheet_name || "数据表", "batch-tag"),
      el("span", count(item.row_count) + " 行", "muted"));
    const role = select([...Object.entries(roles), ["skip", "跳过"]], item.role, "表格类型");
    role.disabled = Boolean(item.role === "skip" && !item.columns.length);
    const year = el("input");
    year.type = "number";
    year.min = 1900;
    year.max = 2099;
    year.placeholder = "检测年份";
    year.value = item.year;
    year.setAttribute("aria-label", "检测年份");
    const years = el("span", item.detected_years.join("、") || "—", "batch-years");
    const badge = el("span");
    const note = el("p", "", "batch-note");
    function refresh() {
      const errors = problems(item);
      year.hidden = !needsYear(item);
      years.hidden = !year.hidden;
      badge.textContent = item.role === "skip" ? "已跳过" : errors.length ? "待核对" : item.selected ? "已就绪" : "未勾选";
      badge.className = "batch-badge " + (errors.length ? "needs-review" : item.selected ? "is-ready" : "");
      note.textContent = item.role === "skip" ? item.skip_reason : errors.join("，");
    }
    function changed() {
      invalidate();
      refresh();
      summarize();
    }
    include.addEventListener("change", () => { item.selected = include.checked; changed(); });
    year.addEventListener("input", () => { item.year = year.value; changed(); });
    role.addEventListener("change", () => run(async () => {
      invalidate();
      try {
        if (role.value === "skip") {
          Object.assign(item, { role: "skip", selected: false, skip_reason: "已手动跳过，可重新选择表格类型。" });
        } else {
          status.textContent = "正在重新识别字段…";
          const result = await request(endpoint + "preview_item", { batch_token: token,
            file_id: item.file_id, sheet_name: item.sheet_name, role: role.value });
          Object.assign(item, draft(result));
        }
        status.textContent = "";
        renderReview();
      } finally {
        role.value = item.role;
      }
    }));
    line.append(include, description, role, year, years, badge);
    box.append(line, note);
    if (item.role !== "skip") {
      const details = el("details");
      const peers = items.filter(p => p !== item && p.role === item.role && p.layout_signature === item.layout_signature);
      details.append(el("summary", "核对字段"));
      details.addEventListener("toggle", () => {
        if (!details.open || details.childElementCount > 1) return;
        details.append(editFields(item, options[item.role], peers, changed, () => {
          for (const peer of peers) {
            peer.mapping = Object.assign(Object.create(null), item.mapping);
            peer.unit_hints = Object.assign(Object.create(null), item.unit_hints);
          }
          invalidate();
          renderReview();
          status.textContent = `已同步 ${peers.length} 张表的字段和单位，保留各表检测年份。`;
        }));
      });
      box.append(details);
    }
    refresh();
    return box;
  }

  function renderReview() {
    summarize();
    filters.replaceChildren();
    for (const [label, test] of [
      ["全部", () => true], ["主检测表", i => i.role === "inspection"],
      ["关联附表", i => !["inspection", "skip"].includes(i.role)],
      ["待核对", i => problems(i).length], ["已跳过", i => i.role === "skip"],
    ]) {
      const control = button(label, () => { filter = label; renderReview(); }, "batch-filter");
      control.setAttribute("aria-pressed", String(label === filter));
      filters.append(control);
      if (filter === label) {
        const visible = items.filter(test);
        cards.replaceChildren(...visible.map(card));
        if (!visible.length) cards.append(el("p", items.length ? "此分类下没有工作表。" : "未找到表格，请继续添加文件。", "muted"));
      }
    }
    notices.replaceChildren();
    const failures = [...skipped, ...items.filter(i => i.role === "skip").map(i => ({
      filename: i.filename + (i.sheet_name ? " / " + i.sheet_name : ""), reason: i.skip_reason,
    }))];
    if (failures.length || ignored) {
      const details = el("details");
      details.append(el("summary", `已跳过或无法读取（${failures.length + ignored}）`));
      if (ignored) details.append(el("p", `选择时已过滤 ${ignored} 份非表格文件。`));
      for (const entry of failures) details.append(el("p", entry.filename + "　" + entry.reason));
      notices.append(details);
    }
  }

  function selectReady(on) {
    for (const item of items) item.selected = on && item.role !== "skip" && !problems(item).length;
    invalidate();
    renderReview();
  }
  quick.append(button("全选就绪项", () => selectReady(true)), button("取消全选", () => selectReady(false)),
    button("继续添加文件", () => show(1)), button("重新选择", () => run(async () => {
      if (token) await removeBatch(token);
      token = "";
      items = []; pending = []; skipped = []; ignored = 0;
      grades.reset();
      name.value = "";
      show(1);
    })));

  function body() {
    if (!name.value.trim()) throw new Error("请填写项目名称。");
    return { batch_token: token, display_name: name.value.trim(), purpose: purpose.value,
      parameters: { highway_grades: grades.entries() },
      items: selected().map(item => {
        const errors = problems(item);
        if (errors.length) throw new Error([item.filename, item.sheet_name, ...errors].filter(Boolean).join(" / "));
        const spec = { file_id: item.file_id, sheet_name: item.sheet_name, role: item.role,
          mapping: item.mapping, unit_hints: item.unit_hints };
        if (needsYear(item)) spec.as_of_year = Number(item.year);
        return spec;
      }) };
  }

  async function precheck() {
    invalidate();
    status.textContent = "正在试算各年度检测记录与附表的匹配情况…";
    const payload = body();
    const result = await request(endpoint + "precheck", payload);
    if (closed) return;
    grades.supplement(result.highway_grades);
    if (JSON.stringify(grades.entries()) !== JSON.stringify(payload.parameters.highway_grades)) {
      grades.element.scrollIntoView?.({ block: "nearest" });
      throw new Error("预检发现新的路线等级，请核对公路技术等级后再次预检。");
    }
    const summary = result.summary;
    const heading = el("div", null, "batch-bar");
    heading.append(el("h3", "预检结果"), el("span", "预检未写入项目", "batch-badge is-ready"));
    preview.append(heading, el("p", `检测年份　${result.years.join("、")}　　路线　${result.routes.join("、")}`),
      el("p", `最新年度 ${count(result.unit_count)} 个单元，历年检测共 ${count(result.panel_rows)} 行。`),
      el("p", `字段冲突 ${count(summary.conflict_count)} 项，边界歧义 ${count(summary.ambiguous_count)} 项。`, "batch-note"));
    const gradeRows = result.highway_grades ?? payload.parameters.highway_grades;
    const confirmed = gradeRows.filter(r => r.grade_source === "engineer_confirmed").length;
    const pendingGrades = gradeRows.filter(r => r.grade_source === "route_inferred_l1").length;
    if (gradeRows.length) {
      preview.append(el("p", `公路技术等级预检结果　工程师已确认 ${confirmed} 条，待确认 ${pendingGrades} 条，待补充 ${gradeRows.length - confirmed - pendingGrades} 条。`));
      for (const row of gradeRows) preview.append(el("p", gradeSummary(row), "muted"));
    }
    for (const warning of result.warnings) preview.append(el("p", warning, "batch-note"));
    const list = el("details");
    list.open = true;
    list.append(el("summary", "各表匹配率（占全部检测行）"));
    for (const row of result.table_results) {
      const line = el("div", null, "batch-rate");
      const label = el("span", [row.filename, row.sheet_name].filter(Boolean).join(" / "));
      if (row.source_data_rows != null) {
        label.append(el("small", ` · 原表 ${count(row.source_data_rows)} 行，其中 ${count(row.rows_with_measurements)} 行有量，共 ${count(row.row_count)} 项实测`));
      }
      line.append(label, el("span", `匹配 ${count(row.matched_rows)} 行　${(100 * row.match_rate).toFixed(1)}%`));
      list.append(line);
    }
    preview.append(list);
    status.textContent = "";
    checked = true;
    step = 3;
    update();
    preview.scrollIntoView?.({ block: "start" });
  }

  async function commit() {
    if (!checked) return;
    status.textContent = "正在创建项目并归档原件，请稍候…";
    const result = await request(endpoint + "commit", body());
    token = "";
    dialog.close();
    await onDone(result.project_id);
  }

  progress.hidden = true;
  show(1);
  if (!dialog.open) dialog.showModal();
}
