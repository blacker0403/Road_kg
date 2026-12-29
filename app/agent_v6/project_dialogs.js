// All maintenance projects use the same versioned workspace contracts.
let hostToken = "";

export function setHostToken(token) {
  hostToken = token;
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function button(text, handler, className = "action-button secondary") {
  const control = node("button", text, className);
  control.type = "button";
  control.addEventListener("click", handler);
  return control;
}

function field(title, input) {
  const label = node("label", null, "field");
  label.append(node("span", title), input);
  return label;
}

function numberInput(value, min = 0, max) {
  const control = node("input");
  control.type = "number";
  control.step = "any";
  control.min = min;
  if (max != null) control.max = max;
  control.value = value ?? "";
  return control;
}

function selectInput(entries, selected) {
  const control = node("select");
  for (const [key, text] of entries) control.append(new Option(text, key));
  if (selected != null) control.value = selected;
  return control;
}

const gradeOptions = [
  ["", "请选择等级"], ["expressway", "高速公路"], ["class_1", "一级公路"],
  ["class_2", "二级公路"], ["class_3", "三级公路"], ["class_4", "四级公路"],
];

// Keep drafts for temporarily deselected sheets, but submit only included routes.
export function highwayGradeEditor(onChange = () => {}) {
  const element = node("section", null, "grade-editor");
  const rows = node("div", null, "grade-rows");
  const head = node("div", null, "table-section-head");
  const drafts = new Map();
  const manual = new Set();
  let visible = [];
  const key = r => JSON.stringify([r.route_id?.trim(), r.start_m ?? null, r.end_m ?? null]);
  const infer = route => /(?:^|[^a-z0-9])[GS]\d+(?![a-z0-9])/i.test(route) || route.includes("高速");
  head.append(node("h3", "公路技术等级核定表"), button("添加路线或区间", () => {
    const draft = makeRow({});
    manual.add(draft);
    render();
    draft.route.focus();
    onChange();
  }, "action-button secondary compact"));
  element.append(head, node("p", "仅补充缺失的技术等级。起终点均留空表示全线，区间按米填写。预填值待确认，仅供 L1 初筛。手动选择等级即记为工程师确认。", "muted"), rows);

  function makeRow(item) {
    const box = node("div", null, "grade-row");
    const route = node("input");
    route.value = item.route_id || "";
    route.placeholder = "如 G80";
    const start = numberInput(item.start_m), end = numberInput(item.end_m);
    start.placeholder = end.placeholder = "全线";
    const suggested = infer(route.value.trim()) || infer(item.route_name || "");
    const grade = selectInput(gradeOptions, item.highway_grade || (suggested ? "expressway" : ""));
    let confirmed = item.grade_source === "engineer_confirmed";
    const origin = node("span");
    const controls = node("div", null, "grade-source");
    const confirm = button("确认等级", () => {
      confirmed = true;
      changed();
    }, "action-button secondary compact");
    const draft = { box, route, read };
    const remove = button("移除", () => {
      draft.removed = true;
      manual.delete(draft);
      render();
      onChange();
    }, "text-button");
    for (const [label, control] of [["路线编码", route], ["起点桩号（米）", start], ["终点桩号（米）", end],
      ["公路技术等级", grade]]) {
      control.setAttribute("aria-label", label);
      box.append(field(label, control));
    }
    controls.append(origin, confirm, remove);
    box.append(controls);
    function describe() {
      confirm.hidden = confirmed || !grade.value;
      origin.className = !confirmed ? "grade-pending" : "grade-confirmed";
      origin.textContent = !grade.value ? "待补充等级" : confirmed ? "工程师已确认"
        : "高速公路（待确认） · 按高速编号/名称预填，可修改";
    }
    function changed() { describe(); onChange(); }
    route.addEventListener("input", () => {
      confirmed = false;
      grade.value = infer(route.value.trim()) ? "expressway" : "";
      changed();
    });
    grade.addEventListener("change", () => { confirmed = Boolean(grade.value); changed(); });
    start.addEventListener("input", changed);
    end.addEventListener("input", changed);
    describe();
    function read(strict) {
      const route_id = route.value.trim();
      if (!grade.value) {
        if (strict && (start.value || end.value || (manual.has(draft) && route_id))) {
          throw new Error(`请为「${route_id || "新增路线"}」选择公路技术等级。`);
        }
        return null;
      }
      if (!route_id && strict) throw new Error("请填写技术等级对应的路线编码。");
      const row = { route_id, highway_grade: grade.value,
        grade_source: confirmed ? "engineer_confirmed" : "route_inferred_l1" };
      if (start.value !== "" || end.value !== "" || start.validity?.badInput || end.validity?.badInput) {
        const a = Number(start.value), b = Number(end.value);
        if (strict && (start.value === "" || end.value === "" || !Number.isFinite(a) || !Number.isFinite(b)
            || a < 0 || b <= a)) throw new Error(`请核对「${route_id}」的起终点桩号，须同时填写且终点大于起点。`);
        if (start.value !== "") row.start_m = a;
        if (end.value !== "") row.end_m = b;
      }
      return row;
    }
    return draft;
  }
  function render() {
    const active = [...visible, ...manual].filter(d => !d.removed);
    rows.replaceChildren(...active.map(d => d.box));
    rows.hidden = !active.length;
  }
  function sync(candidates) {
    const next = new Set();
    for (const item of candidates || []) {
      if (!item.route_id) continue;
      const id = key(item);
      if (!drafts.has(id)) drafts.set(id, makeRow(item));
      next.add(drafts.get(id));
    }
    visible = [...next];
    render();
  }
  function supplement(candidates) {
    // Precheck echoes submitted intervals and may discover routes after remapping.
    // A normalized echo must not duplicate an edited row or reset its confirmation.
    const known = new Set([...visible, ...manual].map(d => d.route.value.trim()));
    for (const item of candidates || []) {
      if (!item.route_id || known.has(item.route_id)) continue;
      const id = key(item);
      if (!drafts.has(id)) drafts.set(id, makeRow(item));
      visible.push(drafts.get(id));
      known.add(item.route_id);
    }
    render();
  }
  function entries(strict = true) {
    const seen = new Set();
    const result = [];
    for (const draft of [...visible, ...manual]) {
      if (draft.removed) continue;
      const item = draft.read(strict);
      if (!item) continue;
      const id = key(item);
      if (strict && seen.has(id)) throw new Error(`「${item.route_id}」的技术等级范围重复，请核对。`);
      seen.add(id);
      result.push(item);
    }
    if (strict) {
      const ends = new Map();
      for (const row of result.filter(r => r.start_m != null).sort((a, b) => a.start_m - b.start_m)) {
        if (row.start_m < (ends.get(row.route_id) ?? 0)) throw new Error(`「${row.route_id}」的技术等级区间重复或重叠，请核对。`);
        ends.set(row.route_id, row.end_m);
      }
    }
    return result;
  }
  function reset() { manual.clear(); drafts.clear(); sync([]); }
  return { element, entries, sync, supplement, reset };
}

export function gradeSummary(entry) {
  const range = entry.start_m == null ? "全线" : `${entry.start_m}–${entry.end_m} 米`;
  const value = gradeOptions.find(([key]) => key && key === entry.highway_grade)?.[1];
  const source = entry.grade_source === "engineer_confirmed" ? "工程师已确认" : "待确认";
  return `${entry.route_id} · ${range} · ${value ? value + " · " + source : "等级待补充"}`;
}

export function dialogContent(dialog, title, subtitle) {
  dialog.classList?.remove("drawer-materials", "drawer-tables");
  const content = dialog.querySelector(`#${dialog.id}-content`);
  const head = node("div", null, "dialog-head");
  const heading = node("h2", title);
  heading.id = `${dialog.id}-title`;
  const close = button("×", () => dialog.close(), "icon-button");
  close.setAttribute("aria-label", "关闭对话框");
  head.append(heading, close);
  content.replaceChildren(head, node("p", subtitle, "panel-subtitle"));
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  return content;
}

function formActions(dialog, form, label, submit) {
  const error = node("p", "", "form-error");
  error.setAttribute("role", "alert");
  const actions = node("div", null, "dialog-actions");
  const save = node("button", label, "action-button");
  save.type = "submit";
  actions.append(button("取消", () => dialog.close()), save);
  form.append(error, actions);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    error.textContent = "";
    save.disabled = true;
    try {
      await submit();
    } catch (err) {
      error.textContent = err.message;
      error.scrollIntoView({ block: "nearest" });
    } finally {
      save.disabled = false;
    }
  });
  return { error, save };
}

export async function request(path, body) {
  const upload = body instanceof FormData;
  const headers = { "X-V6-Host-Token": hostToken };
  if (!upload) headers["Content-Type"] = "application/json";
  const options = body === undefined ? {} : {
    method: "POST",
    headers,
    body: upload ? body : JSON.stringify(body),
  };
  const response = await fetch(`/api/v6/${path}`, options);
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const error = new Error(data?.detail || "请求未完成，请检查本地服务。");
    error.status = response.status;
    throw error;
  }
  return data;
}

export function openImportDialog(dialog, onDone) {
  const content = dialogContent(dialog, "导入新项目", "选择本地检测表，预览并确认字段后创建养护项目。");
  const form = node("form", null, "dialog-form");
  const file = node("input");
  file.type = "file";
  file.accept = ".csv,.xlsx,.parquet";
  file.required = true;
  const name = node("input");
  name.placeholder = "例如 北区年度路况";
  name.required = true;
  name.maxLength = 96;
  file.addEventListener("change", () => {
    if (!name.value && file.files.length) name.value = file.files[0].name.replace(/\.[^.]+$/, "").slice(0, 96);
  });
  form.append(field("检测数据文件", file), node("p", "支持 CSV、Excel（.xlsx）和 Parquet。多张年度工作表可合并导入。", "muted"),
    field("项目名称", name));
  formActions(dialog, form, "上传并预览", async () => {
    if (!name.value.trim()) throw new Error("请填写项目名称。");
    const body = new FormData();
    body.append("file", file.files[0]);
    const staged = await request("projects/upload", body);
    if (!dialog.open) return;
    dialog.close();
    openFieldPicker(staged, name.value.trim(), onDone);
  });
  content.append(form);
}

function makeDraft(proposal) {
  const profile = proposal.profile || {};
  const mapping = proposal.mapping || {};
  const columns = [...new Set([...(profile.columns || []), ...Object.keys(mapping), ...(proposal.unmapped_columns || [])])];
  const rows = columns.map((column) => {
    const [key, year] = (Object.hasOwn(mapping, column) ? mapping[column] : "").split("@");
    return { column, key, year: year || "", unit: proposal.unit_hints?.[column] || "" };
  });
  return { profile, rows, year: profile.suggested_year ?? "", warnings: proposal.ambiguities || [] };
}

function sheetSpec(name, draft) {
  const mapping = Object.create(null);
  const unit_hints = Object.create(null);
  const used = new Set();
  for (const row of draft.rows) {
    if (!row.key) continue;
    const target = row.year ? `${row.key}@${row.year}` : row.key;
    if (used.has(target)) throw new Error(`${name || "数据表"}中有重复匹配，请核对「${row.column}」。`);
    used.add(target);
    mapping[row.column] = target;
    if (row.unit && ["start_m", "end_m", "segment_length_m"].includes(row.key)) unit_hints[row.column] = row.unit;
  }
  const spec = { mapping, unit_hints };
  if (name) spec.sheet_name = name;
  if (!used.has("as_of_year") && ![...used].some((target) => target.includes("@"))) {
    if (!draft.year) throw new Error(`请为「${name || "数据表"}」填写检测年份或匹配年份列。`);
    spec.as_of_year = Number(draft.year);
  }
  return spec;
}

export function openFieldPicker(staged, displayName, onDone) {
  const dialog = document.querySelector("#field-picker");
  const content = dialogContent(dialog, "确认字段映射", `${displayName}　核对原始列、样例和单位。未使用的列请选择“跳过此列”。`);
  const form = node("form", null, "dialog-form");
  const proposal = staged.proposal;
  const options = staged.field_options.map((opt) => typeof opt === "string" ? { key: opt } : opt);
  const byKey = new Map(options.map((opt) => [opt.key, opt]));
  const names = (proposal.profile?.sheet_names?.length ? proposal.profile.sheet_names : proposal.sheets || [])
    .map((sheet) => typeof sheet === "string" ? sheet : sheet.sheet_name || sheet.name).filter(Boolean);
  let active = proposal.profile?.sheet_name || names[0] || "";
  const drafts = new Map([[active, makeDraft(proposal)]]);
  const included = new Set([active]);
  const sheetBar = node("div", null, "sheet-bar");
  const selector = selectInput(names.map((n) => [n, n]), active);
  const include = node("input");
  include.type = "checkbox";
  include.checked = true;
  const includeLabel = node("label", null, "check-label");
  includeLabel.append(include, document.createTextNode("合并此表"));
  const summary = node("span", "", "muted");
  const purpose = selectInput([["assessment", "路况分析与需求储备"], ["portfolio", "项目库排序与计价"]], "assessment");
  const fields = node("div");
  const help = node("p", "需匹配路线编码、检测年份、标准 PCI，以及单元编号或起终点桩号。", "muted");
  if (names.length > 1) {
    sheetBar.append(field("工作表预览", selector), includeLabel, summary);
    form.append(sheetBar);
  }
  const grades = highwayGradeEditor();
  form.append(field("导入用途", purpose), grades.element, help, fields);
  const { save, error } = formActions(dialog, form, "确认导入", async () => {
    if (!included.size) throw new Error("请至少选择一张工作表。");
    const sheets = [...included].map((name) => sheetSpec(name, drafts.get(name)));
    const payload = { staging_token: staged.staging_token, display_name: displayName, purpose: purpose.value };
    payload.parameters = { highway_grades: grades.entries() };
    if (sheets.length > 1) payload.sheets = sheets;
    else {
      const { mapping, ...metadata } = sheets[0];
      payload.mapping = mapping;
      payload.metadata_overrides = metadata;
    }
    const result = await request("projects/confirm_mapping", payload);
    dialog.close();
    await onDone(result.project_id);
  });
  content.append(form);

  function refreshSelection() {
    grades.sync([...included].flatMap(name => drafts.get(name).profile.highway_grades || []));
    include.checked = included.has(active);
    summary.textContent = `已选 ${included.size} / ${names.length} 张`;
    save.disabled = !included.size;
  }

  function renderFields() {
    const draft = drafts.get(active);
    const year = numberInput(draft.year, 1900, 2099);
    year.step = "1";
    year.placeholder = "未匹配年份列时填写";
    year.addEventListener("input", () => { draft.year = year.value; });
    const yearField = field("整表检测年份", year);
    const counter = node("p", "", "muted");
    const table = node("div", null, "field-map");
    const head = node("div", null, "map-row map-heading");
    for (const text of ["原始列与样例", "中文标准字段", "单位 / 指标年份"]) head.append(node("strong", text));
    table.append(head);
    function updateCounts() {
      const count = draft.rows.filter((r) => r.key).length;
      counter.textContent = `${draft.profile.row_count ?? "—"} 行　已匹配 ${count} 列　跳过 ${draft.rows.length - count} 列`;
      yearField.hidden = draft.rows.some((r) => r.key === "as_of_year" || (r.key && r.year));
      year.disabled = yearField.hidden;
    }
    const template = selectInput([["", "跳过此列"], ...options.map((opt) => [opt.key, opt.label || opt.key])]);
    for (const row of draft.rows) {
      const line = node("div", null, "map-row");
      const title = node("div");
      const sample = draft.profile.samples?.[row.column];
      title.append(node("strong", row.column), node("small", sample == null ? "—" : String(sample), "muted"));
      const select = template.cloneNode(true);
      select.setAttribute("aria-label", `${row.column} 对应字段`);
      if (row.key && !byKey.has(row.key)) select.append(new Option(row.key, row.key));
      select.value = row.key;
      const settings = node("div");
      function renderSettings() {
        settings.replaceChildren();
        if (["start_m", "end_m", "segment_length_m"].includes(row.key)) {
          const choices = [["m", "米"], ["km", "千米"]];
          if (row.key !== "segment_length_m") choices.push(["K+m", "K+米"]);
          const units = selectInput(choices, row.unit || "m");
          units.setAttribute("aria-label", `${row.column} 单位`);
          row.unit = units.value;
          units.addEventListener("change", () => { row.unit = units.value; });
          settings.append(units);
        } else if (byKey.get(row.key)?.dated || row.year) {
          const date = numberInput(row.year, 1900, 2099);
          date.step = "1";
          date.placeholder = "随表";
          date.setAttribute("aria-label", `${row.column} 指标年份`);
          date.addEventListener("input", () => {
            row.year = date.value;
            updateCounts();
          });
          settings.append(date);
        }
      }
      select.addEventListener("change", () => {
        row.key = select.value;
        if (!byKey.get(row.key)?.dated) row.year = "";
        renderSettings();
        updateCounts();
      });
      renderSettings();
      line.append(title, select, settings);
      table.append(line);
    }
    fields.replaceChildren(yearField, counter, ...draft.warnings.map((w) => node("p", w, "notice")), table);
    updateCounts();
    refreshSelection();
  }

  include.addEventListener("change", () => {
    if (include.checked) included.add(active);
    else included.delete(active);
    refreshSelection();
  });
  selector.addEventListener("change", async () => {
    const name = selector.value;
    selector.disabled = include.disabled = save.disabled = true;
    error.textContent = "";
    try {
      if (!drafts.has(name)) {
        const preview = await request("projects/preview_sheet", { staging_token: staged.staging_token, sheet_name: name });
        drafts.set(name, makeDraft(preview.proposal || preview));
        included.add(name);
      }
      active = name;
      renderFields();
    } catch (err) {
      selector.value = active;
      error.textContent = err.message;
    } finally {
      selector.disabled = include.disabled = false;
      refreshSelection();
    }
  });
  renderFields();
}

export function openManageDialog(dialog, projects, onDone) {
  const content = dialogContent(dialog, "管理养护项目", "可更改项目名称，或从回收站恢复项目。");
  for (const deleted of [false, true]) {
    const group = projects.filter((p) => Boolean(p.deleted_at) === deleted);
    if (!group.length) continue;
    content.append(node("h3", deleted ? "回收站" : "养护项目"));
    for (const project of group) {
      const box = node("article", null, "result-card");
      const name = node("input");
      name.value = project.display_name || project.project_id;
      name.maxLength = 96;
      name.setAttribute("aria-label", "项目名称");
      const info = node("p", `${project.years.join("、")} 年　${project.unit_count} 个路段单元`, "muted");
      const controls = node("div", null, "action-row");
      const error = node("p", "", "form-error");
      async function change(operation) {
        const body = { expected_version: project.management_version || project.data_version };
        if (operation === "delete") {
          if (!window.confirm(`将「${project.display_name}」移入回收站？之后可以恢复。`)) return;
        } else {
          body.display_name = name.value.trim();
          if (!body.display_name) {
            error.textContent = "请填写项目名称。";
            return;
          }
        }
        for (const control of controls.children) control.disabled = true;
        try {
          await request(`projects/${encodeURIComponent(project.project_id)}/${operation}`, body);
          dialog.close();
          await onDone();
        } catch (err) {
          error.textContent = err.message;
          for (const control of controls.children) control.disabled = false;
        }
      }
      if (deleted) controls.append(button("恢复", () => change("restore")));
      else {
        controls.append(button("改名", () => change("rename")));
        controls.append(button("移入回收站", () => change("delete")));
      }
      box.append(name, info, controls, error);
      content.append(box);
    }
  }
  content.append(button("关闭", () => dialog.close()));
}

const strategies = [
  ["quality", "质量优先"], ["performance", "性能优先"], ["economy", "经济性优先"],
  ["low_carbon", "低碳优先"], ["net_benefit", "净效益优先"], ["service", "服务水平优先"],
];
const decayModels = [
  ["markov", "马尔可夫模型"], ["modified_s", "修正 S 形模型"],
  ["exponential", "指数模型"], ["piecewise", "分段模型"],
];

function renderRates(container, catalog, params, update) {
  const title = node("h3", "工法参考单价");
  container.append(title, node("p", "勾选需要调整的工法。单价以元/平方米计，须满足下限价 ≤ 中位价 ≤ 上限价。", "muted"));
  params.rates ||= {};
  for (const [id, spec] of Object.entries(catalog)) {
    const group = node("details", null, "detail-block rate-group");
    const summary = node("summary", spec.name || id);
    const check = node("input");
    check.type = "checkbox";
    check.checked = Object.hasOwn(params.rates, id);
    const label = node("label", null, "check-label");
    label.append(check, document.createTextNode("采用项目报价"));
    const existing = params.rates[id] || spec;
    const fields = node("div", null, "param-grid");
    const controls = new Map();
    for (const [key, text] of [["price_lo", "下限价"], ["price_mid", "中位价"], ["price_hi", "上限价"],
      ["setup_yuan", "进场费（元）"], ["source", "报价来源（可选）"]]) {
      const control = key === "source" ? node("input") : numberInput(existing[key]);
      if (key === "source") {
        control.maxLength = 160;
        control.value = existing.source || "";
      } else {
        control.required = true;
      }
      controls.set(key, control);
      fields.append(field(text, control));
    }
    function sync() {
      for (const control of controls.values()) control.disabled = !check.checked;
      if (check.checked) {
        const rate = {};
        for (const [key, control] of controls) {
          rate[key] = key === "source" ? control.value.trim() || null : control.value === "" ? null : control.valueAsNumber;
        }
        params.rates[id] = rate;
      } else {
        delete params.rates[id];
      }
      summary.textContent = `${spec.name || id}${check.checked ? " · 项目报价" : ""}`;
      update();
    }
    fields.addEventListener("input", sync);
    check.addEventListener("change", sync);
    for (const control of controls.values()) control.disabled = !check.checked;
    if (check.checked) summary.textContent += " · 项目报价";
    group.append(summary, label, fields);
    container.append(group);
  }
}

export async function openParametersDialog(dialog, projectId, onDone, proposal = null) {
  const content = dialogContent(dialog, "项目参数与预算", "保存后将创建新的参数版本。已有会话保留原参数，下次提问将使用新会话。");
  const loading = node("p", "正在读取参数…", "muted");
  content.append(loading);
  const path = `projects/${encodeURIComponent(projectId)}/parameters`;
  let data;
  try {
    data = await request(path);
  } catch (error) {
    loading.textContent = error.message;
    return;
  }
  if (!dialog.open || !loading.isConnected) return;
  loading.remove();
  const form = node("form", null, "dialog-form");
  if (proposal && proposal.expected_version !== data.expected_version) {
    content.append(node("p", "参数版本已变化，未带入旧条件。请重新打开参数面板。", "notice"));
    return;
  }
  if (proposal) content.append(node("p", "已带入复核值，尚未写入项目。请核对其他参数，点“保存参数”后下次试排生效。", "notice"));
  const params = structuredClone(proposal?.parameters || data.parameters);
  const planning = params.planning;
  const grid = node("div", null, "param-grid");
  const preview = node("div", null, "parameter-summary");
  const grades = highwayGradeEditor(update);
  grades.sync(proposal ? params.highway_grades : data.highway_grades ?? params.highway_grades);
  function update() {
    params.highway_grades = grades.entries(false);
    const amount = n => Number.isFinite(n) ? n.toLocaleString("zh-CN") + " 元" : "未单设";
    const quotes = Object.entries(params.rates || {}).map(([id, r]) =>
      `${data.catalog[id]?.name || "项目工法"} ${r["price_"+planning.cost_basis] ?? "待核"} 元/㎡`);
    const confirmed = params.highway_grades.filter(g=>g.grade_source==="engineer_confirmed").length;
    preview.replaceChildren(...[
      `年度单列预算 ${amount(params.budget_yuan)} · 五年总预算 ${amount(planning.total_yuan)}`,
      planning.annual_yuan.map((n,i)=>`第 ${i+1} 年 ${amount(n)}`).join(" · "),
      `已确认等级 ${confirmed} 条，待确认 ${params.highway_grades.length - confirmed} 条。`,
      `默认宽度 ${params.width_m ?? "待核"} 米 · 折现率 ${Number((100*planning.discount_rate).toFixed(4))}%`,
      quotes.length ? `项目报价　${quotes.join("、")}` : "未启用项目报价，按工法情景参考价计价。",
      "当次明确给出的试算条件优先，实际采用值见方案与年度看板。",
    ].map(text=>node("p",text,"muted")));
  }
  function number(parent, key, title, target = grid) {
    const control = numberInput(parent[key]);
    control.placeholder = "未指定";
    control.addEventListener("input", () => {
      parent[key] = control.value === "" ? null : control.valueAsNumber;
      update();
    });
    target.append(field(title, control));
  }
  function choice(key, title, items) {
    const control = selectInput(items, planning[key]);
    control.addEventListener("change", () => {
      planning[key] = control.value;
      update();
    });
    grid.append(field(title, control));
  }
  number(params, "width_m", "默认车道宽度（米）");
  number(params, "budget_yuan", "年度养护预算（元）");
  number(params, "voi_budget_yuan", "补测预算（元）");
  number(planning, "total_yuan", "五年总预算（元）");
  choice("strategy", "规划策略", strategies);
  choice("metric", "考核指标", [["PQI", "路面技术状况 PQI"], ["MQI", "公路技术状况 MQI"]]);
  choice("decay_model", "衰减模型", decayModels);
  const profile = selectInput([["", "按委托或原项目口径"], ["gd_strict_v1", "广东严格路率 v1 · PQI > 90，路率 > 88%"]], planning.inversion_profile || "");
  profile.addEventListener("change", () => {
    if (profile.value) planning.inversion_profile = profile.value;
    else delete planning.inversion_profile;
    update();
  });
  grid.append(field("未另给目标时的资金反求口径", profile));
  choice("cost_basis", "计价口径", [["lo", "下限价"], ["mid", "中位价"], ["hi", "上限价"]]);
  form.append(grades.element, grid, node("h3", "分年预算上限（元）"));
  const annual = node("div", null, "param-grid annual-grid");
  for (let index = 0; index < 5; index += 1) {
    number(planning.annual_yuan, index, `第 ${index + 1} 年`, annual);
  }
  form.append(annual);
  const rates = node("section");
  renderRates(rates, data.catalog, params, update);
  const details = node("details", null, "detail-block");
  details.append(node("summary", "核对本次参数与计价"), preview);
  if (proposal) details.open = true;
  form.append(rates, details);
  update();
  formActions(dialog, form, "保存参数", async () => {
    params.highway_grades = grades.entries();
    for (const [id, rate] of Object.entries(params.rates)) {
      if (!(rate.price_lo > 0 && rate.price_lo <= rate.price_mid && rate.price_mid <= rate.price_hi)) {
        throw new Error(`请核对「${data.catalog[id]?.name || id}」的单价上下限。`);
      }
    }
    const saved = await request(path, { expected_version: data.expected_version, parameters: params });
    dialog.close();
    await onDone(saved);
  });
  content.append(form);
}

const MATERIAL_ACCEPT = ".docx,.pdf,.md,.txt,.png,.jpg,.jpeg,.webp,.tif,.tiff,.heic";
const MATERIAL_MAX_BYTES = 100 * 1024 * 1024;
const MATERIAL_KEY_RE = /^[0-9a-f]{64}$/;

function parseOptionalYear(control, label) {
  if (control.validity?.badInput) {
    throw new Error(`${label}须为 1900 至 2100 之间的整数年份。`);
  }
  const raw = control.value.trim();
  if (!raw) return null;
  if (!/^\d{4}$/.test(raw)) {
    throw new Error(`${label}须为 1900 至 2100 之间的整数年份。`);
  }
  const year = Number(raw);
  if (!Number.isInteger(year) || year < 1900 || year > 2100) {
    throw new Error(`${label}须在 1900 至 2100 之间。`);
  }
  return year;
}

function yearInput(placeholder = "例如 2025") {
  const control = node("input");
  control.type = "number";
  control.min = "1900";
  control.max = "2100";
  control.step = "1";
  control.placeholder = placeholder;
  control.inputMode = "numeric";
  return control;
}

const MATERIAL_IMAGE_RE = /\.(?:png|jpe?g|webp|tiff?|heic)$/i;

function visionLabel(item) {
  if (item.vision_status === "ok") return "已摘要";
  if (item.vision_status === "endpoint_vision_disabled") return "待开启 --vision";
  if (!item.vision_status || item.vision_status === "not_requested") return "待生成摘要";
  return item.ocr ? "OCR 降级" : "摘要暂不可用";
}

export async function openMaterialsDialog(dialog, projectId, onChanged, allowVision = false) {
  const content = dialogContent(
    dialog,
    "项目补充资料",
    "上传项目级非结构化资料（Word / PDF / Markdown / TXT / 巡查图片），登记后可按适用范围与可用年份在问答中检索引用并定位原件。",
  );
  dialog.classList?.toggle("drawer-materials", true);
  dialog.addEventListener("close", () => dialog.classList?.remove("drawer-materials"), { once: true });

  const loading = node("p", "正在读取项目补充资料…", "muted material-loading");
  content.append(loading);
  const basePath = `projects/${encodeURIComponent(projectId)}/materials`;
  let data;
  try {
    data = await request(basePath);
  } catch (error) {
    if (!dialog.open || !loading.isConnected) return;
    loading.className = "form-error";
    loading.setAttribute("role", "alert");
    loading.textContent = error.message || "无法读取项目补充资料，请稍后重试。";
    const footer = node("div", null, "dialog-actions");
    footer.append(button("关闭", () => dialog.close()));
    content.append(footer);
    return;
  }
  if (!dialog.open || !loading.isConnected) return;
  loading.remove();

  const topics = data.topics || {};
  const topicEntries = Object.entries(topics);
  const defaultKind = Object.hasOwn(topics, "maintenance")
    ? "maintenance"
    : (topicEntries[0]?.[0] || "other");
  if (!topicEntries.length) topicEntries.push(["other", "其他项目资料"]);

  // Section 1: Upload and register supporting material.
  const uploadCard = node("section", null, "material-upload-card");
  const uploadHead = node("div", null, "material-section-head");
  uploadHead.append(node("h3", "上传并登记补充资料"), node("span", "按适用范围与可用年份检索", "badge"));
  const uploadForm = node("form", null, "dialog-form material-form");

  const fileInput = node("input", null, "material-file-input");
  fileInput.type = "file";
  fileInput.accept = MATERIAL_ACCEPT;
  fileInput.required = true;
  const fileHelp = node(
    "p",
    "支持 DOCX、PDF、Markdown、TXT 和巡查图片，单次上限 100 MB。" +
      (allowVision
        ? "上传图片或刷新摘要时，会将去除 EXIF 的图片发送至内网 Qwen 视觉服务，图片可能离开本机。"
        : "当前仅在本机处理图片，保留说明和本地 OCR 结果。使用内网视觉摘要需切换至 Qwen 模式。"),
    "muted material-file-help",
  );

  const hasRegions = Boolean(data.regions?.length);
  const scopeGrid = node("div", null, hasRegions ? "param-grid material-scope-3" : "param-grid");
  const kindSelect = selectInput(topicEntries, defaultKind);
  const routeSelect = selectInput(
    [["", "全项目（不限路线）"], ...(data.routes || []).map((route) => [route, route])],
    "",
  );
  scopeGrid.append(field("资料分类", kindSelect), field("适用路线", routeSelect));

  let regionSelect = null;
  if (hasRegions) {
    regionSelect = selectInput(
      [["", "全项目（不限政区）"], ...data.regions.map((region) => [region, region])],
      "",
    );
    scopeGrid.append(field("适用政区", regionSelect));
  }

  const yearGrid = node("div", null, "param-grid");
  const sourceYearInput = yearInput("例如 2025");
  const availableYearInput = yearInput("例如 2025");
  yearGrid.append(field("成文年份", sourceYearInput), field("可用年份", availableYearInput));

  const tip = node(
    "p",
    "时点提示：填写「可用年份」后，Agent 可在对应及后续年份的问答中直接检索引用；留空则仅作待核线索，系统不会自动推定年份。",
    "material-tip",
  );

  const noteInput = node("textarea", null, "material-note");
  noteInput.rows = 2;
  noteInput.maxLength = 4000;
  noteInput.placeholder = "可补充适用桩号、来源口径或图片要点；无法识别的 PDF 需填写说明。";

  const uploadError = node("p", "", "form-error");
  uploadError.setAttribute("role", "alert");
  const uploadStatus = node("p", "", "material-feedback");
  uploadStatus.setAttribute("role", "status");

  const submitRow = node("div", null, "material-submit-row");
  const submitButton = node("button", "上传并登记资料", "action-button");
  submitButton.type = "submit";
  submitRow.append(submitButton);
  const uploadControls = [
    fileInput,
    kindSelect,
    routeSelect,
    regionSelect,
    sourceYearInput,
    availableYearInput,
    noteInput,
    submitButton,
  ].filter(Boolean);

  uploadForm.append(
    field("选择资料文件", fileInput),
    fileHelp,
    scopeGrid,
    yearGrid,
    tip,
    field("资料说明（选填）", noteInput),
    uploadError,
    uploadStatus,
    submitRow,
  );
  uploadCard.append(uploadHead, uploadForm);

  // Section 2: Registered materials library with keyword search and toggle controls.
  const library = node("section", null, "material-library");
  const libraryHead = node("div", null, "material-library-head");
  const libraryTitle = node("div", null, "material-title-group");
  const counts = node("div", null, "material-counts");
  libraryTitle.append(node("h3", "已登记资料"), counts);

  const searchForm = node("form", null, "material-search-bar");
  const searchInput = node("input");
  searchInput.type = "search";
  searchInput.maxLength = 160;
  searchInput.placeholder = "检索文件名、正文或表格片段…";
  searchInput.setAttribute("aria-label", "检索已登记补充资料");
  const searchButton = node("button", "检索", "action-button secondary compact");
  searchButton.type = "submit";
  const resetButton = button("重置", () => {
    searchInput.value = "";
    refreshList("");
  }, "text-button material-search-reset");
  resetButton.hidden = true;
  searchForm.append(searchInput, searchButton, resetButton);
  libraryHead.append(libraryTitle, searchForm);

  const listError = node("p", "", "form-error");
  listError.setAttribute("role", "alert");
  const visionFeedback = node("p", "", "material-feedback");
  visionFeedback.setAttribute("role", "status");
  const listHost = node("div", null, "material-list");
  library.append(libraryHead, listError, visionFeedback, listHost);

  const footer = node("div", null, "dialog-actions");
  footer.append(button("关闭", () => dialog.close()));
  content.append(uploadCard, library, footer);

  let listSeq = 0;
  let activeQuery = "";
  let latestItems = [];

  function renderCounts(items, query) {
    const activeCount = items.filter((item) => item.active).length;
    const withdrawnCount = items.length - activeCount;
    const pills = [];
    if (query) pills.push(node("span", `匹配 ${items.length} 份`, "badge material-count-match"));
    pills.push(node("span", `已启用 ${activeCount}`, "badge material-count-active"));
    pills.push(node(
      "span",
      `已撤回 ${withdrawnCount}`,
      withdrawnCount ? "badge warn" : "badge material-count-zero",
    ));
    counts.replaceChildren(...pills);
  }

  function renderMaterials(items, query) {
    latestItems = items;
    renderCounts(items, query);
    listHost.replaceChildren();
    if (!items.length) {
      const empty = node("div", null, "material-empty");
      if (query) {
        empty.append(
          node("strong", "未找到匹配片段"),
          node("p", `未在已登记资料中检出与「${query}」相关的文件名、正文或表格片段，可更换关键词或点击「重置」。`, "muted"),
        );
      } else {
        empty.append(
          node("strong", "尚未登记补充资料"),
          node("p", "在上方选择 DOCX、PDF、Markdown、TXT 或现场巡查图片上传登记后，当前会话即可直接检索引用。", "muted"),
        );
      }
      listHost.append(empty);
      return;
    }

    for (const item of items) {
      const card = node("article", null, item.active ? "material-card" : "material-card is-withdrawn");

      const head = node("div", null, "material-card-head");
      const filename = node("strong", item.filename || "未命名资料", "material-filename");
      const pills = node("div", null, "material-pills");
      pills.append(
        node("span", topics[item.kind] || item.kind || "其他", "badge material-topic-pill"),
        node(
          "span",
          item.active ? "已启用" : "已撤回",
          item.active ? "badge material-status-active" : "badge material-status-withdrawn",
        ),
      );
      const image = MATERIAL_IMAGE_RE.test(item.filename || "");
      if (item.ocr) pills.append(node("span", "OCR", "badge material-ocr-pill"));
      if (image) {
        const label = visionLabel(item);
        const tone = item.vision_status === "ok" ? "material-status-active" : "warn";
        pills.append(node("span", label, `badge ${tone}`));
      }
      head.append(filename, pills);

      const meta = node("div", null, "material-meta");
      meta.append(node("span", item.route_id ? `路线 ${item.route_id}` : "全项目", "material-meta-item"));
      if (item.region) meta.append(node("span", `政区 ${item.region}`, "material-meta-item"));
      if (item.segment_id) meta.append(node("span", `单元 ${item.segment_id}`, "material-meta-item"));
      meta.append(node("span", `成文 ${item.source_year ?? "未填"}`, "material-meta-item"));
      if (item.available_year != null) {
        meta.append(node("span", `可用 ${item.available_year}`, "material-meta-item"));
      } else {
        meta.append(node("span", "可用 未指定（仅待核）", "material-meta-item material-meta-warn"));
      }
      meta.append(node("span", `${item.chunk_count ?? item.blocks ?? 0} 个分块`, "material-meta-item"));
      const indexLabel = item.vector_indexed ? "sqlite-vec 已索引" : "sqlite-vec 未索引";
      meta.append(node("span", indexLabel, item.vector_indexed ? "material-meta-item is-indexed" : "material-meta-item"));
      if (item.sha256) {
        const hash = node("span", item.sha256.slice(0, 8), "material-meta-item material-hash");
        hash.title = `文件校验码 ${item.sha256}`;
        meta.append(hash);
      }

      card.append(head, meta);
      if (image && item.vision_summary?.summary_zh) {
        if (item.vision_last_attempt_status && item.vision_last_attempt_status !== "ok") {
          card.append(node("p", "上次刷新未成功，已保留此前的摘要和检索内容。", "muted"));
        }
        const details = node("details", null, "material-vision");
        details.append(node("summary", "视觉摘要"), node("p", item.vision_summary.summary_zh));
        if (item.vision_summary.epistemic_note) details.append(node("p", item.vision_summary.epistemic_note, "muted"));
        card.append(details);
      }

      if (item.hits?.length) {
        const visibleHits = query ? item.hits : item.hits.slice(0, 1);
        const hitsBox = node("div", null, query ? "material-hits" : "material-hits is-preview");
        for (const hit of visibleHits) {
          const hitRow = node("div", null, "material-hit");
          const hitHead = node("div", null, "material-hit-head");
          hitHead.append(node("span", hit.locator || (query ? "命中片段" : "正文预览"), "material-hit-locator"));
          if (hit.related_method) hitHead.append(node("span", `相关工法 · ${hit.related_method}，适用条件另核`, "badge warn"));
          if (hit.ocr) hitHead.append(node("span", "OCR", "material-hit-ocr"));
          hitRow.append(hitHead, node("p", hit.excerpt || "", "material-hit-excerpt"));
          hitsBox.append(hitRow);
        }
        card.append(hitsBox);
      }

      const actions = node("div", null, "material-card-actions");
      const validKey = MATERIAL_KEY_RE.test(item.id || "");
      if (validKey) {
        const download = node("a", "下载原件", "action-button secondary compact");
        download.href = `/api/v6/${basePath}/${item.id}`;
        download.download = item.filename || "";
        download.rel = "noopener";
        actions.append(download);

        if (allowVision && image && item.active) {
          const label = item.vision_summary ? "刷新视觉摘要" : "生成视觉摘要";
          const summarize = button(label, async () => {
            if (summarize.disabled) return;
            summarize.disabled = true;
            summarize.textContent = "正在生成…";
            listError.textContent = "";
            visionFeedback.textContent = "";
            try {
              const result = await request(`${basePath}/${item.id}/summarize_vision`, {});
              onChanged?.(projectId);
              if (!dialog.open || !listHost.isConnected) return;
              const retained = result.vision_summary && result.vision_last_attempt_status &&
                result.vision_last_attempt_status !== "ok";
              visionFeedback.textContent = `「${item.filename}」${retained ? "刷新未成功，已保留此前的摘要" : visionLabel({ ...item, ...result })}`;
              await refreshList(activeQuery);
            } catch (error) {
              if (dialog.open && listHost.isConnected) listError.textContent = error.message || "视觉摘要生成失败，请稍后重试。";
            } finally {
              summarize.disabled = false;
              summarize.textContent = label;
            }
          }, "action-button secondary compact");
          actions.append(summarize);
        }
        const toggle = button(
          item.active ? "撤回" : "恢复启用",
          async () => {
            if (toggle.disabled) return;
            const nextActive = !item.active;
            toggle.disabled = true;
            toggle.textContent = nextActive ? "正在恢复…" : "正在撤回…";
            listError.textContent = "";
            try {
              await request(`${basePath}/${item.id}/active`, { active: nextActive });
              onChanged?.(projectId);
            } catch (error) {
              if (!dialog.open || !listHost.isConnected) return;
              toggle.disabled = false;
              toggle.textContent = item.active ? "撤回" : "恢复启用";
              listError.textContent = error.message || "资料状态更新失败，请重试。";
              return;
            }
            if (!dialog.open || !listHost.isConnected) return;
            item.active = nextActive;
            for (const entry of latestItems) {
              if (entry.id === item.id) entry.active = nextActive;
            }
            const refreshed = await refreshList(activeQuery);
            if (!dialog.open || !listHost.isConnected) return;
            if (!refreshed) {
              renderMaterials(latestItems, activeQuery);
              listError.textContent = "状态已更新，但列表刷新失败，请点击「检索」或重新打开对话框核对。";
            }
          },
          item.active
            ? "action-button secondary compact material-toggle-withdraw"
            : "action-button compact material-toggle-restore",
        );
        actions.append(toggle);
      }
      if (actions.childElementCount) card.append(actions);
      listHost.append(card);
    }
  }

  async function refreshList(query = activeQuery) {
    const cleaned = query.trim().slice(0, 160);
    const seq = ++listSeq;
    activeQuery = cleaned;
    resetButton.hidden = !cleaned;
    listError.textContent = "";
    listHost.classList?.toggle("is-loading", true);
    try {
      const qs = cleaned ? `?${new URLSearchParams({ q: cleaned })}` : "";
      const fresh = await request(basePath + qs);
      if (seq !== listSeq || !dialog.open || !listHost.isConnected) return true;
      renderMaterials(fresh.items || [], cleaned);
      return true;
    } catch (error) {
      if (seq !== listSeq || !dialog.open || !listHost.isConnected) return true;
      listError.textContent = error.message || "资料列表刷新失败，请重试。";
      return false;
    } finally {
      if (seq === listSeq) listHost.classList?.toggle("is-loading", false);
    }
  }

  searchForm.addEventListener("submit", (event) => {
    event.preventDefault();
    refreshList(searchInput.value);
  });

  searchInput.addEventListener("search", () => {
    if (!searchInput.value.trim() && activeQuery) refreshList("");
  });

  uploadForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submitButton.disabled) return;
    uploadError.textContent = "";
    uploadStatus.textContent = "";
    let body;
    try {
      const selectedFile = fileInput.files?.[0];
      if (!selectedFile) throw new Error("请先选择需要上传的资料文件。");
      if (selectedFile.size === 0) throw new Error("所选文件为空，请上传非空 PDF、DOCX、TXT、Markdown 或图片文件。");
      if (selectedFile.size > MATERIAL_MAX_BYTES) throw new Error("上传文件超过大小上限（100 MB）。");
      const sourceYear = parseOptionalYear(sourceYearInput, "成文年份");
      const availableYear = parseOptionalYear(availableYearInput, "可用年份");
      if (sourceYear != null && availableYear != null && availableYear < sourceYear) {
        throw new Error("资料可用年份不得早于成文年份。");
      }
      const scope = {
        kind: kindSelect.value,
        route_id: routeSelect.value || null,
        region: regionSelect ? (regionSelect.value || null) : null,
        source_year: sourceYear,
        available_year: availableYear,
        note: noteInput.value.trim(),
      };
      body = new FormData();
      body.append("file", selectedFile);
      body.append("scope", JSON.stringify(scope));
    } catch (error) {
      uploadError.textContent = error.message;
      uploadError.scrollIntoView?.({ block: "nearest" });
      return;
    }

    for (const control of uploadControls) control.disabled = true;
    submitButton.textContent = "正在解析并登记…";
    uploadForm.setAttribute("aria-busy", "true");
    try {
      const saved = await request(`${basePath}?allow_vision=${allowVision}`, body);
      onChanged?.(projectId);
      if (!dialog.open || !uploadForm.isConnected) return;
      fileInput.value = "";
      noteInput.value = "";
      const blockSummary = `已保留原件，提取 ${saved.chunk_count ?? saved.blocks ?? 0} 个分块`;
      const ocrSummary = saved.ocr ? "，含图片 OCR" : "";
      uploadStatus.textContent = saved.available_year != null
        ? `已登记「${saved.filename}」（${blockSummary}${ocrSummary}，可用年 ${saved.available_year}），在 ${saved.available_year} 年及后续分析时点的问答中可检索引用。`
        : `已登记「${saved.filename}」（${blockSummary}${ocrSummary}，未指定可用年份），当前仅保留为待核线索，常规问答默认不直接引用。`;
      searchInput.value = "";
      await refreshList("");
    } catch (error) {
      if (!dialog.open || !uploadForm.isConnected) return;
      uploadError.textContent = error.message || "上传并登记失败，请核对文件与填写内容。";
      uploadError.scrollIntoView?.({ block: "nearest" });
    } finally {
      for (const control of uploadControls) control.disabled = false;
      submitButton.textContent = "上传并登记资料";
      uploadForm.setAttribute("aria-busy", "false");
    }
  });

  renderMaterials(data.items || [], "");
}

const TABLE_ACCEPT = ".xlsx,.csv,.parquet";
const TABLE_MAX_BYTES = 100 * 1024 * 1024;
const TABLE_ID_RE = /^tbl_[0-9a-f]{16}$/;
const STAGING_TOKEN_RE = /^[0-9a-f]{32}$/;
const TABLE_FORMATS_RE = /\.(xlsx|csv|parquet)$/i;

const TABLE_ROLE_LABELS = {
  inspection: "主检测表",
  inspection_append: "追加年度检测表",
  distress_detail: "病害明细表",
  maintenance_history: "建养历史台账表",
  environment: "自然环境数据表",
  traffic: "路面交通流量表",
  structure: "路面结构信息表",
  section: "路段基础信息表",
};

const TABLE_ROLE_GRANULARITY = {
  traffic: "收费站断面 / 方向区间",
  structure: "结构层方向区间",
  section: "路线区段",
  inspection_append: "年度检测观测",
  distress_detail: "检测年 / 方向 / 车道 / 病害",
  maintenance_history: "养护年份 / 施工区间",
  environment: "观测年 / 方向区间",
};

const TABLE_SECTION_BLOCKS = [
  ["", "主段 / 通用"],
  ["1", "分段一"],
  ["2", "分段二"],
  ["3", "分段三"],
  ["4", "分段四"],
  ["5", "分段五"],
];

const TABLE_AUDIT_LABELS = {
  distress_detail_ambiguous_boundary: "病害范围无法归入单一检测单元",
  distress_pavement_type_conflict: "病害记录与实测路面类型不一致",
  maintenance_date_conflict: "养护日期与记录年份或起止顺序冲突",
  environment_ambiguous_boundary: "有多条同等覆盖的环境记录",
  traffic_esal_conflict: "累计标准轴载次数与实测值冲突",
  traffic_value_conflict: "自然交通量冲突（保留实测值）",
  traffic_heavy_exceeds_measured_natural: "重车数大于实测自然交通量（未覆盖）",
  traffic_ambiguous_boundary: "交通量桩号边界歧义（未关联）",
  structure_pavement_type_conflict: "路面类型冲突（保留实测值）",
  structure_category_conflict: "构造物类别冲突（保留实测值）",
  structure_thickness_conflict: "结构层厚度校验冲突（未写入厚度）",
  structure_ambiguous_boundary: "路面结构桩号边界歧义（未关联）",
  opening_year_after_survey: "通车年份晚于检测年（未计算服役年限）",
  section_ambiguous_boundary: "路段信息桩号边界歧义（未关联）",
};

function formatTableCount(value) {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toLocaleString("zh-CN")
    : "—";
}

function formatTableYears(years) {
  if (!Array.isArray(years) || !years.length) return "—";
  const sorted = [...new Set(years.filter((y) => y != null))].sort((a, b) => Number(a) - Number(b));
  if (!sorted.length) return "—";
  return sorted.length > 3 ? `${sorted[0]}–${sorted.at(-1)} 年` : `${sorted.join("、")} 年`;
}

function formatRatioPercent(value) {
  return typeof value === "number" && Number.isFinite(value)
    ? `${(value * 100).toFixed(1)}%`
    : "—";
}

function auditCodeLabel(code) {
  return Object.hasOwn(TABLE_AUDIT_LABELS, code) ? TABLE_AUDIT_LABELS[code] : (code || "未知审计项");
}

function normalizeFieldOptions(options) {
  return (options || []).map((opt) => (typeof opt === "string" ? { key: opt, label: opt } : opt));
}

function makeTableDraft(proposal, role) {
  const profile = proposal?.profile || {};
  const mapping = proposal?.mapping || {};
  const columns = [...new Set([
    ...(profile.columns || []),
    ...Object.keys(mapping),
    ...(proposal?.unmapped_columns || []),
  ])];
  const rows = columns.map((column) => {
    const rawTarget = Object.hasOwn(mapping, column) ? String(mapping[column] || "") : "";
    const parts = role === "distress_detail" ? [rawTarget] : rawTarget.split("@");
    const key = parts[0] || "";
    const suffix = parts[1] || "";
    return {
      column,
      key,
      block: role === "section" ? suffix : "",
      year: role === "inspection_append" ? suffix : "",
      unit: proposal?.unit_hints?.[column] || "",
    };
  });
  return {
    profile,
    rows,
    year: profile.suggested_year ?? "",
    warnings: proposal?.ambiguities || [],
    missingFields: proposal?.missing_fields || [],
  };
}

function buildTableSheetSpec(name, draft, role) {
  const mapping = Object.create(null);
  const unit_hints = Object.create(null);
  const used = new Set();
  for (const row of draft.rows) {
    if (!row.key) continue;
    let target = row.key;
    if (role === "section" && row.block) {
      target = `${row.key}@${row.block}`;
    } else if (role === "inspection_append" && row.year) {
      const yearText = String(row.year).trim();
      if (!/^\d{4}$/.test(yearText)) {
        throw new Error(`请核对「${row.column}」的指标年份（须为四位年份）。`);
      }
      target = `${row.key}@${yearText}`;
    }
    if (used.has(target)) {
      throw new Error(`${name || "当前表格"}中存在重复字段映射，请核对「${row.column}」。`);
    }
    used.add(target);
    mapping[row.column] = target;
    const stakeKeys = role === "inspection_append"
      ? ["start_m", "end_m", "segment_length_m"]
      : ["start_m", "end_m"];
    if (row.unit && stakeKeys.includes(row.key)) {
      unit_hints[row.column] = row.unit;
    }
  }
  if (!used.size) {
    throw new Error(`请至少为「${name || "当前表格"}」映射关键字段。`);
  }
  const spec = { mapping, unit_hints };
  if (name) spec.sheet_name = name;
  if (role === "inspection_append" && !used.has("as_of_year") && ![...used].some((t) => t.includes("@"))) {
    const yearRaw = String(draft.year ?? "").trim();
    if (!yearRaw) {
      throw new Error(`请为「${name || "追加年度检测表"}」填写整表检测年份或映射年份列。`);
    }
    if (!/^\d{4}$/.test(yearRaw)) {
      throw new Error("整表检测年份须为 1900 至 2100 之间的四位整数。");
    }
    const yearNum = Number(yearRaw);
    if (!Number.isInteger(yearNum) || yearNum < 1900 || yearNum > 2100) {
      throw new Error("整表检测年份须在 1900 至 2100 之间。");
    }
    spec.as_of_year = yearNum;
  }
  return spec;
}

function buildTableSelectionPayload(staged, expectedVersion) {
  const role = staged.role;
  const includedSheets = [...staged.included].filter((name) => staged.drafts.has(name));
  if (role === "inspection_append" && includedSheets.length > 1) {
    const sheets = includedSheets.map((sheetName) => buildTableSheetSpec(sheetName, staged.drafts.get(sheetName), role));
    return {
      staging_token: staged.stagingToken,
      role: "inspection_append",
      sheets,
      expected_version: expectedVersion,
    };
  }
  const sheetName = role === "inspection_append" ? includedSheets[0] : staged.activeSheet;
  if (role === "inspection_append" && !includedSheets.length) {
    throw new Error("请至少选择一张需要追加的工作表。");
  }
  const draft = staged.drafts.get(sheetName);
  if (!draft) throw new Error("当前工作表草稿不可用，请重新选择工作表。");
  const spec = buildTableSheetSpec(sheetName, draft, role);
  const payload = {
    staging_token: staged.stagingToken,
    role,
    mapping: spec.mapping,
    unit_hints: spec.unit_hints,
    expected_version: expectedVersion,
  };
  if (spec.sheet_name) payload.sheet_name = spec.sheet_name;
  if (spec.as_of_year != null) payload.metadata_overrides = { as_of_year: spec.as_of_year };
  return payload;
}

export async function openTablesDialog(dialog, projectId, onDone, onStaged) {
  const content = dialogContent(
    dialog,
    "关联结构化附表",
    "可追加年度检测数据，或关联病害、路段、结构、交通、建养历史和自然环境资料。先预览匹配结果，确认后生效，随时可停用。",
  );
  const basePath = `projects/${encodeURIComponent(projectId)}/tables`;

  let staged = null;
  let previewResult = null;
  let previewSnapshot = null;
  let conflictState = null;
  let wizardBusy = false;
  let inFlightWrites = 0;
  let confirmInFlight = false;
  let listSeq = 0;

  function discardStaged(token) {
    if (!token || !STAGING_TOKEN_RE.test(token)) return;
    fetch(`/api/v6/${basePath}/staging/${token}`, {
      method: "DELETE",
      headers: { "X-V6-Host-Token": hostToken },
    }).catch(() => {});
  }

  function clearStagedAndDiscard() {
    const token = staged?.stagingToken || null;
    if (staged) staged.stagingToken = null;
    staged = null;
    previewResult = null;
    previewSnapshot = null;
    conflictState = null;
    discardStaged(token);
  }

  function notifyDone() {
    return Promise.resolve().then(() => onDone?.()).catch(() => {});
  }

  function onDialogCancel(event) {
    if (inFlightWrites > 0) event.preventDefault();
  }

  dialog.classList?.toggle("drawer-tables", true);
  dialog.addEventListener("cancel", onDialogCancel);
  dialog.addEventListener("close", () => {
    dialog.classList?.remove("drawer-tables");
    dialog.removeEventListener?.("cancel", onDialogCancel);
    if (!confirmInFlight) clearStagedAndDiscard();
  }, { once: true });

  const loading = node("p", "正在读取项目关联表格…", "muted table-loading");
  content.append(loading);

  let initial;
  try {
    initial = await request(basePath);
  } catch (error) {
    if (!dialog.open || !loading.isConnected) return;
    loading.className = "form-error";
    loading.setAttribute("role", "alert");
    loading.textContent = error.message || "无法读取项目结构化附表，请稍后重试。";
    const footer = node("div", null, "dialog-actions");
    footer.append(button("关闭", () => dialog.close()));
    content.append(footer);
    return;
  }
  if (!dialog.open || !loading.isConnected) return;
  loading.remove();

  let rolesMap = { ...TABLE_ROLE_LABELS, ...(initial.roles || {}) };
  let currentDataVersion = initial.data_version || "";
  let currentSummary = initial.summary || {};
  let currentItems = initial.items || [];
  let currentBaseSources = initial.base_sources || [];

  const roleLabel = (role) => Object.hasOwn(TABLE_ROLE_LABELS, role) ? TABLE_ROLE_LABELS[role]
    : Object.hasOwn(rolesMap, role) ? rolesMap[role] : (role || "未分类");
  const tableRoles = () => Object.keys(TABLE_ROLE_GRANULARITY).map((key) => [key, roleLabel(key)]);

  const host = node("div", null, "table-workbench");
  const overviewHost = node("section", null, "table-overview-strip");
  const gradePanel = node("details", null, "detail-block table-grade-panel");
  gradePanel.append(node("summary", "按路线或桩号区间核定公路技术等级"));
  const gradeHost = node("div");
  gradePanel.append(gradeHost);
  let gradeLoading = false;
  gradePanel.addEventListener("toggle", async () => {
    if (!gradePanel.open || gradeLoading) return;
    gradeLoading = true;
    const path = `projects/${encodeURIComponent(projectId)}/parameters`;
    gradeHost.replaceChildren(node("p", "正在读取等级…", "muted"));
    try {
      const data = await request(path);
      if (!dialog.open || !gradeHost.isConnected) return;
      const form = node("form", null, "dialog-form");
      const grades = highwayGradeEditor();
      grades.sync(data.highway_grades ?? data.parameters.highway_grades);
      form.append(grades.element, node("p", "单独保存为项目参数版本。已上传的附表和映射会保留，保存后请重新试关联。", "muted"));
      const message = node("p", "", "table-feedback");
      message.setAttribute("role", "status");
      const { save } = formActions(dialog, form, "保存技术等级", async () => {
        if (wizardBusy || inFlightWrites) throw new Error("请等待当前附表操作完成。");
        const parameters = { ...data.parameters, highway_grades: grades.entries() };
        wizardBusy = true;
        inFlightWrites += 1;
        try {
          await request(path, { expected_version: data.expected_version, parameters });
          invalidatePreview();
          await notifyDone();
          if (!dialog.open || !gradeHost.isConnected) return;
          gradeHost.replaceChildren(message);
          message.textContent = "技术等级已保存。折叠后重新展开可继续核定。";
          gradeLoading = false;
        } finally {
          inFlightWrites -= 1;
          wizardBusy = false;
        }
      });
      save.setAttribute("aria-label", "保存技术等级");
      gradeHost.replaceChildren(form);
    } catch (error) {
      gradeLoading = false;
      gradeHost.replaceChildren(node("p", error.message, "form-error"));
    }
  });
  const wizardCard = node("section", null, "table-wizard-card");
  const registrySection = node("section", null, "table-registry");
  const footer = node("div", null, "dialog-actions");
  footer.append(button("关闭", () => dialog.close()));
  host.append(overviewHost, gradePanel, wizardCard, registrySection);
  content.append(host, footer);

  // Persistent wizard status banner (e.g., confirmation or conflict version refresh).
  const wizardHead = node("div", null, "table-section-head");
  const wizardTitle = node("h3", "新增关联表 / 追加年度检测表");
  const stepPills = node("div", null, "table-step-pills");
  const pillStep1 = node("span", "1 上传识别", "table-step-pill");
  const pillStep2 = node("span", "2 核对映射", "table-step-pill");
  const pillStep3 = node("span", "3 试关联确认", "table-step-pill");
  stepPills.append(pillStep1, pillStep2, pillStep3);
  wizardHead.append(wizardTitle, stepPills);

  const wizardStatus = node("p", "", "table-feedback");
  wizardStatus.setAttribute("role", "status");
  const step1Host = node("div", null, "table-step-upload");
  const step2Host = node("div", null, "table-step-mapping");
  const step3Host = node("div", null, "table-step-preview");
  const conflictHost = node("div", null, "table-conflict-host");
  wizardCard.append(wizardHead, wizardStatus, step1Host, step2Host, conflictHost, step3Host);

  // Registry host containers.
  const registryHead = node("div", null, "table-registry-head");
  const registryTitle = node("div", null, "table-title-group");
  const registryCounts = node("div", null, "material-counts");
  registryTitle.append(node("h3", "已登记检测原件与关联附表"), registryCounts);
  registryHead.append(registryTitle);
  const listError = node("p", "", "form-error");
  listError.setAttribute("role", "alert");
  const registryBody = node("div", null, "table-registry-body");
  registrySection.append(registryHead, listError, registryBody);

  // Step 1 form elements.
  const uploadForm = node("form", null, "dialog-form table-upload-form");
  const uploadGrid = node("div", null, "table-upload-grid");
  const fileInput = node("input", null, "material-file-input");
  fileInput.type = "file";
  fileInput.accept = TABLE_ACCEPT;
  fileInput.required = true;
  const roleEntries = [
    ["", "自动识别（推荐）"],
    ...tableRoles(),
  ];
  const preRoleSelect = selectInput(roleEntries, "");
  uploadGrid.append(field("选择结构化表格（.xlsx / .csv / .parquet）", fileInput), field("表格类型（可选预选）", preRoleSelect));
  const ruleNote = node(
    "p",
    "保留已有实测指标，按检测时点匹配附表。单文件上限 100 MB。",
    "table-rule-note",
  );
  const uploadError = node("p", "", "form-error");
  uploadError.setAttribute("role", "alert");
  const uploadActions = node("div", null, "material-submit-row");
  const uploadButton = node("button", "上传并识别表头", "action-button");
  uploadButton.type = "submit";
  uploadActions.append(uploadButton);
  uploadForm.append(uploadGrid, ruleNote, uploadError, uploadActions);
  step1Host.append(uploadForm);

  function syncStepPills() {
    const step = !staged ? 1 : (previewResult && previewSnapshot) ? 3 : 2;
    pillStep1.className = `table-step-pill${step === 1 ? " is-active" : " is-done"}`;
    pillStep2.className = `table-step-pill${step === 2 ? " is-active" : step > 2 ? " is-done" : ""}`;
    pillStep3.className = `table-step-pill${step === 3 ? " is-active" : ""}`;
    step1Host.hidden = Boolean(staged);
    step2Host.hidden = !staged;
    step3Host.hidden = !staged || !previewResult || !previewSnapshot;
  }

  function renderOverview() {
    const s = currentSummary || {};
    overviewHost.replaceChildren();
    const head = node("div", null, "table-overview-head");
    head.append(node("strong", "当前附表关联概览"));
    const ver = node("span", currentDataVersion ? `数据版本 ${currentDataVersion.slice(0, 8)}` : "数据版本 待核", "badge table-version-badge");
    if (currentDataVersion) ver.title = currentDataVersion;
    head.append(ver);

    const grid = node("div", null, "table-overview-grid");
    const tiles = [
      ["交通流量匹配", `${formatTableCount(s.traffic_matched_rows ?? 0)} 行`, (s.roles_present || []).includes("traffic") ? "已启用交通表" : "未关联"],
      ["路面结构匹配", `${formatTableCount(s.structure_matched_rows ?? 0)} 行`, (s.roles_present || []).includes("structure") ? "已启用结构表" : "未关联"],
      ["路段信息匹配", `${formatTableCount(s.section_matched_rows ?? 0)} 行`, (s.roles_present || []).includes("section") ? "已启用路段表" : "未关联"],
      ["追加年度检测", `${formatTableCount(s.appended_source_count ?? 0)} 份`, `已启用附表 ${formatTableCount(s.active_table_count ?? 0)} 份`],
      ["病害明细匹配", `${formatTableCount(s.distress_matched_rows ?? 0)} 行`, s.has_distress_detail ? "按检测年度匹配" : "未关联"],
      ["养护历史匹配", `${formatTableCount(s.maintenance_history_matched_rows ?? 0)} 行`, s.has_maintenance_history ? "按养护年份截断" : "未关联"],
      ["环境资料匹配", `${formatTableCount(s.environment_matched_rows ?? 0)} 行`, s.has_environment_data ? "仅作风险提示" : "未关联"],
      ["本地案例", `${formatTableCount(s.local_case_count ?? 0)} 个`, "养护前后观测配对"],
    ];
    for (const [label, value, sub] of tiles) {
      const tile = node("div", null, "table-overview-tile");
      tile.append(node("span", label), node("strong", value), node("small", sub, "muted"));
      grid.append(tile);
    }

    const caps = node("div", null, "table-capability-row");
    const capItems = [
      ["含重车交通数据", "重车交通数据 · 未关联", Boolean(s.has_heavy_traffic)],
      ["沥青面层厚度 · 已关联", "沥青面层厚度 · 未关联", Boolean(s.has_asphalt_thickness)],
      ["服役年限 · 已计算", "服役年限 · 未关联", Boolean(s.has_service_age)],
    ];
    for (const [unlockedLabel, lockedLabel, unlocked] of capItems) {
      caps.append(node("span", unlocked ? unlockedLabel : lockedLabel, unlocked ? "badge table-cap-unlocked" : "badge table-cap-locked"));
    }
    if ((s.conflict_count || 0) > 0) {
      caps.append(node("span", `字段冲突 ${formatTableCount(s.conflict_count)} 条`, "badge warn"));
    }
    if ((s.ambiguous_count || 0) > 0) {
      caps.append(node("span", `边界歧义 ${formatTableCount(s.ambiguous_count)} 条`, "badge warn"));
    }
    if (currentDataVersion) {
      for (const [file, caption] of [["conflicts", "导出冲突逐桩复核单"], ["cement", "导出水泥独立核查表"]]) {
        const link = node("a", caption, "action-button secondary compact");
        link.href = `/api/v6/${basePath}/${file}.csv?data_version=${encodeURIComponent(currentDataVersion)}`;
        caps.append(link);
      }
    }
    overviewHost.append(head, grid, caps);
  }

  function renderConflictBanner() {
    conflictHost.replaceChildren();
    if (!conflictState) return;
    const banner = node("div", null, "table-conflict-banner");
    banner.setAttribute("role", "alert");
    const textWrap = node("div", null, "table-conflict-copy");
    textWrap.append(
      node("strong", "项目数据版本已更新（409 冲突）"),
      node("p", conflictState.message || "其他操作已更新当前项目版本。当前已上传文件与字段映射已保留，请刷新版本后重新试关联。"),
    );
    const retryBtn = button("刷新版本后重试", async () => {
      if (retryBtn.disabled) return;
      retryBtn.disabled = true;
      retryBtn.textContent = "正在刷新版本…";
      const ok = await refreshTables();
      if (!dialog.open || !host.isConnected) return;
      if (ok) {
        previewResult = null;
        previewSnapshot = null;
        conflictState = null;
        step3Host.replaceChildren();
        renderConflictBanner();
        syncStepPills();
        wizardStatus.textContent = `已刷新至最新数据版本 ${currentDataVersion.slice(0, 8)}，当前映射已保留，请重新点击「试关联预览」核对后再确认。`;
      } else {
        retryBtn.disabled = false;
        retryBtn.textContent = "刷新版本后重试";
      }
    }, "action-button compact");
    banner.append(textWrap, retryBtn);
    conflictHost.append(banner);
  }

  function invalidatePreview() {
    if (!previewResult && !previewSnapshot && !conflictState) return;
    previewResult = null;
    previewSnapshot = null;
    conflictState = null;
    step3Host.replaceChildren();
    renderConflictBanner();
    syncStepPills();
  }

  function formatMissingFieldLabel(spec, byKey) {
    return String(spec)
      .split("|")
      .map((part) => byKey.get(part)?.label || part)
      .join(" 或 ");
  }

  function remainingMissingFields(draft, role, byKey) {
    const mappedKeys = new Set(draft.rows.filter((r) => r.key).map((r) => r.key));
    const hasDatedYear = draft.rows.some((r) => r.key && r.year);
    const hasSheetYear = Boolean(String(draft.year ?? "").trim());
    const result = [];
    for (const raw of draft.missingFields || []) {
      const parts = String(raw).split("|");
      const satisfied = parts.some((key) => {
        if (key === "as_of_year") return mappedKeys.has("as_of_year") || hasDatedYear || (role === "inspection_append" && hasSheetYear);
        return mappedKeys.has(key);
      });
      if (!satisfied) result.push(formatMissingFieldLabel(raw, byKey));
    }
    return result;
  }

  function renderStep3() {
    step3Host.replaceChildren();
    if (!staged || !previewResult || !previewSnapshot) {
      syncStepPills();
      return;
    }
    const preview = previewResult;
    const role = preview.role || staged.role;
    const summary = preview.summary || {};

    const head = node("div", null, "table-preview-head");
    const titleWrap = node("div", null, "table-title-group");
    titleWrap.append(
      node("h4", "试关联覆盖率与冲突预览"),
      node("span", roleLabel(role), "badge material-topic-pill"),
      node("span", "预览未写入项目，确认后生效", "badge table-preview-draft-badge"),
    );
    head.append(titleWrap);

    const kpiGrid = node("div", null, "table-preview-kpis");
    const conflicts = summary.conflict_count ?? 0;
    const ambiguous = summary.ambiguous_count ?? 0;
    const tiles = role === "inspection_append"
      ? [
        ["新增检测行", formatTableCount(preview.row_count), false],
        ["追加后总行数", formatTableCount(preview.panel_rows), false],
        ["新增覆盖年份", formatTableYears(preview.item?.years), false],
        ["字段冲突", formatTableCount(conflicts), conflicts > 0],
        ["边界歧义", formatTableCount(ambiguous), ambiguous > 0],
      ]
      : [
        ...(role === "distress_detail" ? [
          ["原表数据行", formatTableCount(preview.item?.source_data_rows), false],
          ["有病害量的行", formatTableCount(preview.item?.rows_with_measurements), false],
          ["非空实测项（含零）", formatTableCount(preview.row_count), false],
        ] : [["源表行数", formatTableCount(preview.row_count), false]]),
        ["关联 / 面板行", `${formatTableCount(preview.matched_rows)} / ${formatTableCount(preview.panel_rows)}`, false],
        ["面板覆盖率", preview.panel_rows > 0 ? `${((preview.matched_rows / preview.panel_rows) * 100).toFixed(1)}%` : "—", false],
        ["字段冲突", formatTableCount(conflicts), conflicts > 0],
        ["边界歧义", formatTableCount(ambiguous), ambiguous > 0],
      ];
    for (const [label, value, isWarn] of tiles) {
      const tile = node("div", null, isWarn ? "table-preview-kpi is-warn" : "table-preview-kpi");
      tile.append(node("span", label), node("strong", value));
      kpiGrid.append(tile);
    }

    const capRow = node("div", null, "table-capability-row");
    capRow.append(node("span", "关联后数据覆盖：", "muted"));
    for (const [unlockedLabel, lockedLabel, active] of [
      ["含重车交通数据", "重车交通数据 · 未关联", Boolean(summary.has_heavy_traffic)],
      ["沥青面层厚度 · 已关联", "沥青面层厚度 · 未关联", Boolean(summary.has_asphalt_thickness)],
      ["服役年限 · 已计算", "服役年限 · 未关联", Boolean(summary.has_service_age)],
    ]) {
      capRow.append(node("span", active ? unlockedLabel : lockedLabel, active ? "badge table-cap-unlocked" : "badge table-cap-locked"));
    }

    const causalBanner = node(
      "p",
      "保留已有实测值，冲突可在项目账本中复核。病害按检测年匹配，交通、环境和养护资料按检测年截断。",
      "table-causal-banner",
    );

    step3Host.append(head, kpiGrid, capRow, causalBanner);

    const auditCounts = preview.audit_counts || {};
    const auditEntries = Object.entries(auditCounts).filter(([, count]) => count > 0);
    const auditPreview = preview.audit_preview || [];
    if (auditEntries.length || auditPreview.length) {
      const auditBox = node("div", null, "table-audit-section");
      auditBox.append(node("h4", "审计冲突与边界歧义明细（预览前 10 条）"));
      if (auditEntries.length) {
        const badges = node("div", null, "table-audit-badges");
        for (const [code, count] of auditEntries) {
          badges.append(node("span", `${auditCodeLabel(code)} · ${formatTableCount(count)}`, "badge warn"));
        }
        auditBox.append(badges);
      }
      if (auditPreview.length) {
        const wrap = node("div", null, "table-wrap");
        const tbl = node("table", null, "data-table table-audit-table");
        const trHead = tbl.createTHead().insertRow();
        for (const colTitle of ["类型", "路段", "年份", "覆盖比例", "来源定位"]) {
          const th = node("th", colTitle);
          th.scope = "col";
          trHead.append(th);
        }
        const tbody = tbl.createTBody();
        for (const ev of auditPreview) {
          const tr = tbody.insertRow();
          const vals = [
            auditCodeLabel(ev.code),
            ev.segment_id || "—",
            ev.as_of_year != null ? String(ev.as_of_year) : "—",
            formatRatioPercent(ev.coverage_ratio),
            ev.source_locator || "—",
          ];
          for (const v of vals) {
            const td = tr.insertCell();
            td.textContent = v;
          }
        }
        wrap.append(tbl);
        auditBox.append(wrap);
      }
      step3Host.append(auditBox);
    }

    const confirmError = node("p", "", "form-error");
    confirmError.setAttribute("role", "alert");
    const actionRow = node("div", null, "material-submit-row table-confirm-row");
    const confirmBtn = button("确认关联并更新项目版本", async () => {
      if (wizardBusy || confirmBtn.disabled || !staged) return;
      confirmError.textContent = "";
      conflictState = null;
      renderConflictBanner();
      if (!previewSnapshot) {
        confirmError.textContent = "请先执行「试关联预览」，核对无误后再确认关联。";
        return;
      }
      const snapshotPayload = previewSnapshot.payload;
      const doneName = staged.filename;
      const doneFallbackRole = staged.role;
      const submittedToken = staged.stagingToken;
      inFlightWrites += 1;
      confirmInFlight = true;
      wizardBusy = true;
      confirmBtn.disabled = true;
      confirmBtn.textContent = "正在确认并更新项目…";
      setStep2ControlsDisabled(true);
      try {
        const confirmed = await request(`${basePath}/confirm`, snapshotPayload);
        // Token consumed on server; clear immediately so close handlers never DELETE it.
        if (staged?.stagingToken === submittedToken) staged.stagingToken = null;
        staged = null;
        previewResult = null;
        previewSnapshot = null;
        conflictState = null;
        if (confirmed.data_version) currentDataVersion = confirmed.data_version;
        if (confirmed.summary) currentSummary = confirmed.summary;
        const donePromise = notifyDone();
        if (!dialog.open || !host.isConnected) {
          await donePromise;
          return;
        }
        const doneRole = confirmed.role || doneFallbackRole;
        const doneRowCount = confirmed.row_count;
        const sourceQuantity = doneRole === "distress_detail"
          ? `原表 ${formatTableCount(confirmed.item?.source_data_rows)} 行，实测 ${formatTableCount(doneRowCount)} 项`
          : `源表 ${formatTableCount(doneRowCount)} 行`;
        const doneMatched = confirmed.matched_rows;
        const donePanel = confirmed.panel_rows;
        const refreshed = await refreshTables();
        await donePromise;
        if (!dialog.open || !host.isConnected) return;
        if (!refreshed) {
          renderOverview();
          renderRegistry();
        }
        const verTag = currentDataVersion ? currentDataVersion.slice(0, 8) : "已更新";
        wizardStatus.textContent = doneRole === "inspection_append"
          ? `已追加「${doneName}」（${roleLabel(doneRole)}，新增 ${formatTableCount(doneRowCount)} 行，当前面板共 ${formatTableCount(donePanel)} 行，数据版本 ${verTag}）。${refreshed ? "" : "列表刷新失败，请稍后重新打开核对。"}`
          : `已确认关联「${doneName}」（${roleLabel(doneRole)}，${sourceQuantity}，匹配 ${formatTableCount(doneMatched)} / ${formatTableCount(donePanel)} 面板行，数据版本 ${verTag}）。${refreshed ? "" : "列表刷新失败，请稍后重新打开核对。"}`;
        renderStep2();
        renderStep3();
        renderConflictBanner();
      } catch (error) {
        if (!dialog.open || !host.isConnected) {
          if (staged?.stagingToken === submittedToken) staged.stagingToken = null;
          staged = null;
          previewResult = null;
          previewSnapshot = null;
          discardStaged(submittedToken);
          return;
        }
        if (error.status === 409) {
          previewResult = null;
          previewSnapshot = null;
          renderStep3();
          conflictState = {
            message: error.message || "项目数据版本已变化，请刷新版本后重新试关联。",
            phase: "confirm",
          };
          renderConflictBanner();
        } else {
          confirmError.textContent = error.message || "确认关联失败，请检查映射与原表数据。";
        }
      } finally {
        confirmInFlight = false;
        inFlightWrites = Math.max(0, inFlightWrites - 1);
        wizardBusy = false;
        if (dialog.open && host.isConnected) {
          confirmBtn.disabled = false;
          confirmBtn.textContent = "确认关联并更新项目版本";
          setStep2ControlsDisabled(false);
        }
      }
    }, "action-button");
    actionRow.append(confirmBtn);
    step3Host.append(confirmError, actionRow);
    syncStepPills();
  }

  let step2Controls = [];
  let step2RowControls = [];
  let step2YearControl = null;
  let step2YearField = null;
  function setStep2ControlsDisabled(disabled) {
    for (const ctrl of step2Controls) {
      if (ctrl) ctrl.disabled = disabled;
    }
    for (const entry of step2RowControls) {
      if (entry.fieldSel) entry.fieldSel.disabled = disabled;
      for (const child of entry.settingsCell.children) {
        child.disabled = disabled;
      }
    }
    if (step2YearControl) {
      step2YearControl.disabled = disabled || Boolean(step2YearField?.hidden);
    }
  }

  function renderStep2() {
    step2Host.replaceChildren();
    step2Controls = [];
    step2RowControls = [];
    step2YearControl = null;
    step2YearField = null;
    if (!staged) {
      syncStepPills();
      return;
    }
    const role = staged.role;
    const draft = staged.drafts.get(staged.activeSheet);
    if (!draft) {
      syncStepPills();
      return;
    }

    // Banner: filename + detected role badge + re-select file button.
    const banner = node("div", null, "table-staged-banner");
    const fileInfo = node("div", null, "table-staged-file");
    fileInfo.append(
      node("strong", staged.filename, "table-staged-name"),
      node("span", `自动识别：${roleLabel(staged.detectedRole)}`, "badge material-topic-pill"),
    );
    const resetTopBtn = button("重新选择文件", () => {
      if (wizardBusy) return;
      clearStagedAndDiscard();
      renderStep2();
      renderStep3();
      renderConflictBanner();
      syncStepPills();
    }, "text-button");
    banner.append(fileInfo, resetTopBtn);

    // Controls: editable role dropdown, optional sheet dropdown, optional multi-sheet merge checkbox.
    const controlsBar = node("div", null, "table-mapping-controls");
    const roleSelect = selectInput(tableRoles(), role);
    roleSelect.setAttribute("aria-label", "表格类型");
    controlsBar.append(field("表格类型", roleSelect));

    let sheetSelect = null;
    let includeCheck = null;
    let includeSummary = null;
    if (staged.sheetNames.length > 1) {
      sheetSelect = selectInput(staged.sheetNames.map((n) => [n, n]), staged.activeSheet);
      sheetSelect.setAttribute("aria-label", "选择工作表");
      controlsBar.append(field("工作表", sheetSelect));
      if (role === "inspection_append") {
        includeCheck = node("input");
        includeCheck.type = "checkbox";
        includeCheck.checked = staged.included.has(staged.activeSheet);
        const includeLabel = node("label", null, "check-label table-merge-check");
        includeLabel.append(includeCheck, document.createTextNode("合并此表"));
        includeSummary = node("span", `已选 ${staged.included.size} / ${staged.sheetNames.length} 张`, "muted table-merge-count");
        controlsBar.append(includeLabel, includeSummary);
      }
    }

    // Optional whole-sheet as_of_year input for inspection_append.
    let yearField = null;
    let yearControl = null;
    if (role === "inspection_append") {
      yearControl = numberInput(draft.year, 1900, 2099);
      yearControl.step = "1";
      yearControl.placeholder = "未映射年份列时填写";
      yearControl.setAttribute("aria-label", "整表检测年份");
      yearField = field("整表检测年份", yearControl);
      controlsBar.append(yearField);
    }

    const alertsHost = node("div", null, "table-mapping-alerts");
    const toolbar = node("div", null, "table-map-toolbar");
    const mapCounter = node("span", "", "muted");
    let filterToggleBtn = null;
    if (draft.rows.length > 12) {
      filterToggleBtn = button("", () => {
        staged.onlyMatched = !staged.onlyMatched;
        syncRowFilter();
      }, "text-button table-filter-toggle");
      toolbar.append(mapCounter, filterToggleBtn);
    } else {
      toolbar.append(mapCounter);
    }

    const tableMap = node("div", null, "field-map table-field-map");
    const thirdColLabel = role === "section"
      ? "单位 / 所属分段"
      : role === "inspection_append"
        ? "单位 / 指标年份"
        : "桩号单位";
    const mapHead = node("div", null, "map-row table-map-row map-heading");
    for (const label of ["原始列与样例", "标准字段", thirdColLabel]) {
      mapHead.append(node("strong", label));
    }
    tableMap.append(mapHead);

    const selectTemplate = selectInput([
      ["", "跳过此列"],
      ...staged.fieldOptions.map((opt) => [opt.key, opt.label || opt.key]),
    ]);
    const rowElements = [];

    function syncAlertsAndCounts() {
      const matchedCount = draft.rows.filter((r) => r.key).length;
      const totalCols = draft.rows.length;
      mapCounter.textContent = `${formatTableCount(draft.profile?.row_count)} 行 · 已匹配 ${matchedCount} 列 · 跳过 ${totalCols - matchedCount} 列`;
      if (filterToggleBtn) {
        filterToggleBtn.textContent = staged.onlyMatched
          ? `显示全部列（${totalCols}）`
          : `仅显示已匹配列（${matchedCount}）`;
      }
      if (yearField && yearControl) {
        const hasYearCol = draft.rows.some((r) => r.key === "as_of_year" || (r.key && r.year));
        yearField.hidden = hasYearCol;
        yearControl.disabled = hasYearCol;
      }
      if (includeSummary) {
        includeSummary.textContent = `已选 ${staged.included.size} / ${staged.sheetNames.length} 张`;
      }
      alertsHost.replaceChildren();
      const missing = remainingMissingFields(draft, role, staged.byKey);
      if (missing.length) {
        alertsHost.append(node("p", `待补关键字段：${missing.join("、")}`, "notice"));
      }
      for (const warn of draft.warnings || []) {
        alertsHost.append(node("p", warn, "notice"));
      }
    }

    function syncRowFilter() {
      for (const entry of rowElements) {
        entry.line.hidden = Boolean(staged.onlyMatched && !entry.row.key);
      }
      syncAlertsAndCounts();
    }

    for (const row of draft.rows) {
      const line = node("div", null, "map-row table-map-row");
      const titleCell = node("div");
      const sample = draft.profile?.samples?.[row.column];
      titleCell.append(
        node("strong", row.column),
        node("small", sample == null ? "—" : String(sample), "muted"),
      );

      const fieldSel = selectTemplate.cloneNode(true);
      fieldSel.setAttribute("aria-label", `${row.column} 标准字段`);
      if (row.key && !staged.byKey.has(row.key)) {
        fieldSel.append(new Option(row.key, row.key));
      }
      fieldSel.value = row.key;

      const settingsCell = node("div", null, "table-row-settings");
      function renderRowSettings() {
        settingsCell.replaceChildren();
        if (!row.key) return;
        if (role === "section") {
          const blockSel = selectInput(TABLE_SECTION_BLOCKS, row.block || "");
          blockSel.setAttribute("aria-label", `${row.column} 所属分段`);
          blockSel.addEventListener("change", () => {
            row.block = blockSel.value;
            invalidatePreview();
          });
          settingsCell.append(blockSel);
          if (row.key === "start_m" || row.key === "end_m") {
            const unitSel = selectInput([["m", "米"], ["km", "千米"], ["K+m", "K+米"]], row.unit || "m");
            unitSel.setAttribute("aria-label", `${row.column} 桩号单位`);
            row.unit = unitSel.value;
            unitSel.addEventListener("change", () => {
              row.unit = unitSel.value;
              invalidatePreview();
            });
            settingsCell.append(unitSel);
          }
        } else if (role === "inspection_append") {
          if (["start_m", "end_m", "segment_length_m"].includes(row.key)) {
            const choices = [["m", "米"], ["km", "千米"]];
            if (row.key !== "segment_length_m") choices.push(["K+m", "K+米"]);
            const unitSel = selectInput(choices, row.unit || "m");
            unitSel.setAttribute("aria-label", `${row.column} 单位`);
            row.unit = unitSel.value;
            unitSel.addEventListener("change", () => {
              row.unit = unitSel.value;
              invalidatePreview();
            });
            settingsCell.append(unitSel);
          } else if (staged.byKey.get(row.key)?.dated || row.year) {
            const yrInput = numberInput(row.year, 1900, 2099);
            yrInput.step = "1";
            yrInput.placeholder = "随表";
            yrInput.setAttribute("aria-label", `${row.column} 指标年份`);
            yrInput.addEventListener("input", () => {
              row.year = yrInput.value;
              syncAlertsAndCounts();
              invalidatePreview();
            });
            settingsCell.append(yrInput);
          }
        } else if (row.key === "start_m" || row.key === "end_m") {
          const unitSel = selectInput([["m", "米"], ["km", "千米"], ["K+m", "K+米"]], row.unit || "m");
          unitSel.setAttribute("aria-label", `${row.column} 桩号单位`);
          row.unit = unitSel.value;
          unitSel.addEventListener("change", () => {
            row.unit = unitSel.value;
            invalidatePreview();
          });
          settingsCell.append(unitSel);
        }
      }

      fieldSel.addEventListener("change", () => {
        row.key = fieldSel.value;
        if (!row.key) {
          row.block = "";
          row.year = "";
          row.unit = "";
        } else {
          if (role !== "section") row.block = "";
          if (role !== "inspection_append" || !staged.byKey.get(row.key)?.dated) row.year = "";
        }
        renderRowSettings();
        syncRowFilter();
        invalidatePreview();
      });

      renderRowSettings();
      line.append(titleCell, fieldSel, settingsCell);
      tableMap.append(line);
      rowElements.push({ row, line });
      step2RowControls.push({ fieldSel, settingsCell });
    }

    const mappingError = node("p", "", "form-error");
    mappingError.setAttribute("role", "alert");

    const actionRow = node("div", null, "material-submit-row table-step2-actions");
    const resetBtn = button("重新选择文件", () => {
      if (wizardBusy) return;
      clearStagedAndDiscard();
      renderStep2();
      renderStep3();
      renderConflictBanner();
      syncStepPills();
    });
    const previewBtn = button("试关联预览", async () => {
      if (wizardBusy || previewBtn.disabled || !staged) return;
      mappingError.textContent = "";
      wizardStatus.textContent = "";
      conflictState = null;
      renderConflictBanner();
      let payload;
      try {
        payload = buildTableSelectionPayload(staged, currentDataVersion);
      } catch (err) {
        mappingError.textContent = err.message;
        return;
      }
      wizardBusy = true;
      previewBtn.textContent = "正在试关联预览…";
      setStep2ControlsDisabled(true);
      try {
        const res = await request(`${basePath}/preview_join`, payload);
        if (!dialog.open || !host.isConnected || !staged) return;
        const resolvedVersion = res.data_version || currentDataVersion;
        if (res.data_version) currentDataVersion = res.data_version;
        const snapshotPayload = structuredClone(payload);
        snapshotPayload.expected_version = resolvedVersion;
        previewSnapshot = { payload: snapshotPayload, dataVersion: resolvedVersion };
        previewResult = res;
        renderStep3();
      } catch (error) {
        if (!dialog.open || !host.isConnected) return;
        if (error.status === 409) {
          previewResult = null;
          previewSnapshot = null;
          renderStep3();
          conflictState = {
            message: error.message || "项目数据版本已变化，请刷新版本后重新试关联。",
            phase: "preview",
          };
          renderConflictBanner();
        } else {
          mappingError.textContent = error.message || "试关联预览失败，请检查表头映射与数据格式。";
        }
      } finally {
        wizardBusy = false;
        if (dialog.open && host.isConnected) {
          previewBtn.textContent = "试关联预览";
          setStep2ControlsDisabled(false);
        }
      }
    }, "action-button");
    actionRow.append(resetBtn, previewBtn);

    step2Controls = [roleSelect, sheetSelect, includeCheck, filterToggleBtn, resetTopBtn, resetBtn, previewBtn].filter(Boolean);
    step2YearControl = yearControl;
    step2YearField = yearField;

    async function switchPreviewSheet(nextRole, nextSheet, roleChanged) {
      if (wizardBusy || !staged) return;
      mappingError.textContent = "";
      invalidatePreview();
      if (!roleChanged && nextRole === "inspection_append" && staged.drafts.has(nextSheet)) {
        staged.activeSheet = nextSheet;
        renderStep2();
        return;
      }
      wizardBusy = true;
      setStep2ControlsDisabled(true);
      const prevRole = staged.role;
      const prevSheet = staged.activeSheet;
      try {
        const body = { staging_token: staged.stagingToken, role: nextRole };
        if (nextSheet) body.sheet_name = nextSheet;
        const res = await request(`${basePath}/preview_sheet`, body);
        if (!dialog.open || !host.isConnected || !staged) return;
        if (res.data_version) currentDataVersion = res.data_version;
        const resolvedRole = res.role || nextRole;
        const proposal = res.proposal || {};
        const resolvedSheet = proposal.profile?.sheet_name || nextSheet || "";
        const fieldOptions = normalizeFieldOptions(res.field_options || []);
        const nextDraft = makeTableDraft(proposal, resolvedRole);
        if (roleChanged) {
          staged.role = resolvedRole;
          staged.fieldOptions = fieldOptions;
          staged.byKey = new Map(fieldOptions.map((o) => [o.key, o]));
          staged.activeSheet = resolvedSheet;
          staged.drafts = new Map([[resolvedSheet, nextDraft]]);
          staged.included = new Set([resolvedSheet]);
          staged.onlyMatched = false;
        } else {
          staged.activeSheet = resolvedSheet;
          staged.drafts.set(resolvedSheet, nextDraft);
          if (resolvedRole === "inspection_append") staged.included.add(resolvedSheet);
          else staged.included = new Set([resolvedSheet]);
        }
        renderStep2();
      } catch (error) {
        if (!dialog.open || !host.isConnected) return;
        roleSelect.value = prevRole;
        if (sheetSelect) sheetSelect.value = prevSheet;
        mappingError.textContent = error.message || "切换表格类型或工作表失败，请重试。";
      } finally {
        wizardBusy = false;
        if (dialog.open && host.isConnected) setStep2ControlsDisabled(false);
      }
    }

    roleSelect.addEventListener("change", () => {
      switchPreviewSheet(roleSelect.value, staged.activeSheet, true);
    });

    if (sheetSelect) {
      sheetSelect.addEventListener("change", () => {
        switchPreviewSheet(staged.role, sheetSelect.value, false);
      });
    }

    if (includeCheck) {
      includeCheck.addEventListener("change", () => {
        if (includeCheck.checked) staged.included.add(staged.activeSheet);
        else staged.included.delete(staged.activeSheet);
        syncAlertsAndCounts();
        invalidatePreview();
      });
    }

    if (yearControl) {
      yearControl.addEventListener("input", () => {
        draft.year = yearControl.value;
        syncAlertsAndCounts();
        invalidatePreview();
      });
    }

    step2Host.append(banner, controlsBar, alertsHost, toolbar, tableMap, mappingError, actionRow);
    syncRowFilter();
    syncStepPills();
  }

  function renderTableCard(item, { isBaseline = false } = {}) {
    const active = isBaseline ? true : Boolean(item.active);
    const cardClass = isBaseline
      ? "table-item-card is-baseline"
      : active
        ? "table-item-card"
        : "table-item-card is-inactive";
    const card = node("article", null, cardClass);

    const head = node("div", null, "table-item-head");
    head.append(node("strong", item.filename || item.source_file || "未命名表格", "material-filename"));
    const pills = node("div", null, "material-pills");
    pills.append(node("span", roleLabel(item.role), "badge material-topic-pill"));
    if (isBaseline) {
      pills.append(node("span", "固定基线", "badge material-status-active"));
    } else {
      pills.append(node(
        "span",
        active ? "已启用" : "已停用",
        active ? "badge material-status-active" : "badge material-status-withdrawn",
      ));
    }
    head.append(pills);

    const meta = node("div", null, "table-item-meta");
    if (!isBaseline && TABLE_ROLE_GRANULARITY[item.role]) {
      meta.append(node("span", TABLE_ROLE_GRANULARITY[item.role], "material-meta-item"));
    }
    if (item.years?.length) {
      meta.append(node("span", `年份 ${formatTableYears(item.years)}`, "material-meta-item"));
    }
    if (item.role === "distress_detail") {
      if (item.source_data_rows != null && item.rows_with_measurements != null) {
        const blank = item.source_data_rows - item.rows_with_measurements;
        meta.append(node("span", `原表 ${formatTableCount(item.source_data_rows)} 行，${formatTableCount(item.rows_with_measurements)} 行有量，${formatTableCount(blank)} 行无已映射实测量`, "material-meta-item"));
      }
      meta.append(node("span", `非空实测 ${formatTableCount(item.row_count)} 项（含零），按单元和年份匹配`, "material-meta-item"));
    } else if (item.row_count != null) {
      meta.append(node("span", `源表 ${formatTableCount(item.row_count)} 行`, "material-meta-item"));
    }
    if (!isBaseline && item.role !== "inspection_append" && item.matched_rows != null) {
      meta.append(node(
        "span",
        `匹配 ${formatTableCount(item.matched_rows)} 行`,
        active && item.matched_rows > 0 ? "material-meta-item table-meta-matched" : "material-meta-item",
      ));
    }
    if (item.sheets?.length > 1) {
      meta.append(node("span", `合并 ${item.sheets.length} 张工作表`, "material-meta-item"));
    } else if (item.sheet_name) {
      meta.append(node("span", `工作表 ${item.sheet_name}`, "material-meta-item"));
    }
    if (item.source_sha256) {
      const hash = node("span", item.source_sha256.slice(0, 8), "material-meta-item material-hash");
      hash.title = `文件校验码 ${item.source_sha256}`;
      meta.append(hash);
    }
    card.append(head, meta);

    if (!isBaseline && TABLE_ID_RE.test(item.table_id || "")) {
      const actions = node("div", null, "table-item-actions");
      const download = node("a", "下载原件", "action-button secondary compact");
      download.href = `/api/v6/${basePath}/${item.table_id}`;
      download.download = item.filename || "";
      download.rel = "noopener";
      actions.append(download);

      const toggle = button(
        active ? "停用回滚" : "重新启用",
        async () => {
          if (toggle.disabled) return;
          const nextActive = !active;
          toggle.disabled = true;
          toggle.textContent = nextActive ? "正在启用…" : "正在停用…";
          listError.textContent = "";
          inFlightWrites += 1;
          let updated;
          try {
            updated = await request(`${basePath}/${item.table_id}/active`, { active: nextActive });
          } catch (error) {
            if (dialog.open && host.isConnected) {
              toggle.disabled = false;
              toggle.textContent = active ? "停用回滚" : "重新启用";
              listError.textContent = error.message || "更新表格状态失败，请稍后重试。";
            }
            return;
          } finally {
            inFlightWrites = Math.max(0, inFlightWrites - 1);
          }
          const donePromise = updated?.unchanged ? Promise.resolve() : notifyDone();
          if (!dialog.open || !host.isConnected) {
            await donePromise;
            return;
          }
          if (updated.data_version) currentDataVersion = updated.data_version;
          if (updated.summary) currentSummary = updated.summary;
          item.active = nextActive;
          for (const entry of currentItems) {
            if (entry.table_id === item.table_id) entry.active = nextActive;
          }
          for (const entry of currentBaseSources) {
            if (entry.table_id === item.table_id) entry.active = nextActive;
          }
          invalidatePreview();
          const refreshed = await refreshTables();
          await donePromise;
          if (!dialog.open || !host.isConnected) return;
          if (!refreshed) {
            renderOverview();
            renderRegistry();
            listError.textContent = "状态已更新，但列表刷新失败，请重新打开对话框核对最新覆盖统计。";
          }
        },
        active
          ? "action-button secondary compact material-toggle-withdraw"
          : "action-button compact material-toggle-restore",
      );
      actions.append(toggle);
      card.append(actions);
    }
    return card;
  }

  function renderRegistry() {
    const tables = currentItems.filter((item) => item.role !== "inspection_append");
    const baseSources = currentBaseSources.length
      ? currentBaseSources
      : currentItems.filter((item) => item.role === "inspection_append");
    const activeTables = tables.filter((t) => t.active).length;

    registryCounts.replaceChildren(
      node("span", `年度检测 ${baseSources.length} 份`, "badge"),
      node("span", `关联附表 ${activeTables} / ${tables.length} 份`, "badge"),
    );

    registryBody.replaceChildren();

    // Subsection A: Annual inspection sources (base + appended).
    const baseGroup = node("div", null, "table-registry-group");
    baseGroup.append(node("h4", "年度检测原件", "table-group-title"));
    const baseList = node("div", null, "table-card-list");
    if (baseSources.length) {
      baseSources.forEach((src, index) => {
        const isBaseline = index === 0 && src.role === "inspection" && !src.table_id;
        baseList.append(renderTableCard(src, { isBaseline }));
      });
    } else {
      const emptyBase = node("div", null, "table-empty");
      emptyBase.append(node("strong", "暂无检测原件记录"), node("p", "当前项目检测来源信息暂不可用。", "muted"));
      baseList.append(emptyBase);
    }
    baseGroup.append(baseList);

    // Subsection B: Supplemental structured tables.
    const suppGroup = node("div", null, "table-registry-group");
    suppGroup.append(node("h4", "关联结构化附表", "table-group-title"));
    const suppList = node("div", null, "table-card-list");
    if (tables.length) {
      for (const tbl of tables) suppList.append(renderTableCard(tbl));
    } else {
      const emptySupp = node("div", null, "table-empty");
      emptySupp.append(
        node("strong", "尚未关联结构化附表"),
        node("p", "可上传病害明细、路段基础、路面结构、交通量、养护历史或沿线环境表。先预览匹配结果，确认后再关联到检测单元。", "muted"),
      );
      suppList.append(emptySupp);
    }
    suppGroup.append(suppList);

    registryBody.append(baseGroup, suppGroup);
  }

  async function refreshTables() {
    const seq = ++listSeq;
    listError.textContent = "";
    registryBody.classList?.toggle("is-loading", true);
    try {
      const fresh = await request(basePath);
      if (seq !== listSeq || !dialog.open || !host.isConnected) return true;
      rolesMap = { ...TABLE_ROLE_LABELS, ...(fresh.roles || rolesMap) };
      currentDataVersion = fresh.data_version || currentDataVersion;
      currentSummary = fresh.summary || {};
      currentItems = fresh.items || [];
      currentBaseSources = fresh.base_sources || [];
      renderOverview();
      renderRegistry();
      return true;
    } catch (error) {
      if (seq !== listSeq || !dialog.open || !host.isConnected) return true;
      listError.textContent = error.message || "表格列表刷新失败，请稍后重试。";
      return false;
    } finally {
      if (seq === listSeq) registryBody.classList?.toggle("is-loading", false);
    }
  }

  uploadForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (wizardBusy || uploadButton.disabled) return;
    uploadError.textContent = "";
    wizardStatus.textContent = "";
    conflictState = null;
    renderConflictBanner();

    const selectedFile = fileInput.files?.[0];
    try {
      if (!selectedFile) throw new Error("请先选择需要上传的表格文件。");
      if (selectedFile.size === 0) throw new Error("所选文件为空，请上传非空 .xlsx、.csv 或 .parquet 文件。");
      if (selectedFile.size > TABLE_MAX_BYTES) throw new Error("上传文件超过大小上限（100 MB）。");
      if (!TABLE_FORMATS_RE.test(selectedFile.name || "")) {
        throw new Error("仅支持 .xlsx、.csv 或 .parquet 格式的结构化表格。");
      }
    } catch (err) {
      uploadError.textContent = err.message;
      return;
    }

    const body = new FormData();
    body.append("file", selectedFile);
    const chosenRole = preRoleSelect.value;
    const url = chosenRole
      ? `${basePath}/upload?${new URLSearchParams({ role: chosenRole })}`
      : `${basePath}/upload`;

    wizardBusy = true;
    fileInput.disabled = preRoleSelect.disabled = uploadButton.disabled = true;
    uploadButton.textContent = "正在上传并识别表头…";
    uploadForm.setAttribute("aria-busy", "true");
    try {
      const res = await request(url, body);
      if (!dialog.open || !host.isConnected) {
        discardStaged(res.staging_token);
        return;
      }
      if (staged?.stagingToken && staged.stagingToken !== res.staging_token) {
        discardStaged(staged.stagingToken);
      }
      if (res.roles) rolesMap = { ...TABLE_ROLE_LABELS, ...res.roles };
      onStaged?.(projectId);
      if (res.data_version) currentDataVersion = res.data_version;
      const role = res.role || res.proposal?.role || "section";
      const detectedRole = res.proposal?.detected_role || role;
      const proposal = res.proposal || {};
      const sheetNames = (proposal.profile?.sheet_names || []).filter(Boolean);
      const activeSheet = proposal.profile?.sheet_name || sheetNames[0] || "";
      const fieldOptions = normalizeFieldOptions(res.field_options || []);
      const draft = makeTableDraft(proposal, role);
      staged = {
        stagingToken: res.staging_token,
        filename: res.filename || selectedFile.name,
        role,
        detectedRole,
        sheetNames,
        activeSheet,
        fieldOptions,
        byKey: new Map(fieldOptions.map((o) => [o.key, o])),
        drafts: new Map([[activeSheet, draft]]),
        included: new Set([activeSheet]),
        onlyMatched: false,
      };
      previewResult = null;
      previewSnapshot = null;
      conflictState = null;
      fileInput.value = "";
      renderOverview();
      renderStep2();
      renderStep3();
      renderConflictBanner();
    } catch (error) {
      if (!dialog.open || !host.isConnected) return;
      uploadError.textContent = error.message || "上传并识别表格失败，请核对文件格式与表头。";
    } finally {
      wizardBusy = false;
      if (dialog.open && host.isConnected) {
        fileInput.disabled = preRoleSelect.disabled = uploadButton.disabled = false;
        uploadButton.textContent = "上传并识别表头";
        uploadForm.setAttribute("aria-busy", "false");
      }
    }
  });

  renderOverview();
  renderRegistry();
  syncStepPills();
}

export async function deleteRequest(path) {
  const response = await fetch(`/api/v6/${path}`, { method: "DELETE", headers: { "X-V6-Host-Token": hostToken } });
  if (!response.ok && response.status !== 404) throw new Error("清理暂存文件失败，请重试。");
}
