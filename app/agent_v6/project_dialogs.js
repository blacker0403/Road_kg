// Region imports and changes use the same versioned workspace contracts as V5.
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

function dialogContent(dialog, title, subtitle) {
  dialog.classList?.remove("drawer-materials");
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
  const content = dialogContent(dialog, "导入地区数据", "选择本地检测表，预览并确认字段后创建独立地区项目。");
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
  form.append(field("导入用途", purpose), help, fields);
  const { save, error } = formActions(dialog, form, "确认导入", async () => {
    if (!included.size) throw new Error("请至少选择一张工作表。");
    const sheets = [...included].map((name) => sheetSpec(name, drafts.get(name)));
    const payload = { staging_token: staged.staging_token, display_name: displayName, purpose: purpose.value };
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
  const content = dialogContent(dialog, "管理项目", "默认路网只读。地区项目可改名、移入回收站或恢复。");
  const regional = projects.filter((p) => p.project_id !== "road_kg_default");
  if (!regional.length) content.append(node("p", "尚未导入地区项目。", "muted"));
  for (const deleted of [false, true]) {
    const group = regional.filter((p) => Boolean(p.deleted_at) === deleted);
    if (!group.length) continue;
    content.append(node("h3", deleted ? "回收站" : "地区项目"));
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
        const body = { expected_version: project.management_version };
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
      else controls.append(button("改名", () => change("rename")), button("移入回收站", () => change("delete")));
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

export async function openParametersDialog(dialog, projectId, onDone) {
  const builtIn = projectId === "road_kg_default";
  const subtitle = builtIn
    ? "默认路网只读，以下为试算参考价。导入地区数据后可编辑项目预算和报价。"
    : "保存会生成新的参数版本。已有会话保留原版本，下一次提问将使用新会话。";
  const content = dialogContent(dialog, "项目参数与预算", subtitle);
  const loading = node("p", "正在读取参数…", "muted");
  content.append(loading);
  const path = `projects/${encodeURIComponent(projectId)}/parameters`;
  let data;
  try {
    data = await request(builtIn ? "project_parameters" : path);
  } catch (error) {
    loading.textContent = error.message;
    return;
  }
  if (!dialog.open || !loading.isConnected) return;
  loading.remove();
  if (builtIn) {
    content.append(node("h3", "工法参考价（元/平方米）"));
    const list = node("dl", null, "rate-list");
    for (const [id, spec] of Object.entries(data.catalog)) {
      list.append(node("dt", spec.name || id), node("dd", `${spec.price_lo ?? "—"} / ${spec.price_mid ?? "—"} / ${spec.price_hi ?? "—"}`));
    }
    content.append(node("p", "依次为下限价、中位价和上限价。", "muted"), list, button("关闭", () => dialog.close()));
    return;
  }
  const form = node("form", null, "dialog-form");
  const params = structuredClone(data.parameters);
  const planning = params.planning;
  const grid = node("div", null, "param-grid");
  const preview = node("pre");
  function update() {
    preview.textContent = JSON.stringify(params, null, 2);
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
  choice("cost_basis", "计价口径", [["lo", "下限价"], ["mid", "中位价"], ["hi", "上限价"]]);
  form.append(grid, node("h3", "分年预算上限（元）"));
  const annual = node("div", null, "param-grid annual-grid");
  for (let index = 0; index < 5; index += 1) {
    number(planning.annual_yuan, index, `第 ${index + 1} 年`, annual);
  }
  form.append(annual);
  const rates = node("section");
  renderRates(rates, data.catalog, params, update);
  const details = node("details", null, "detail-block");
  details.append(node("summary", "高级参数 JSON 预览"), preview);
  form.append(rates, details);
  update();
  formActions(dialog, form, "保存参数", async () => {
    for (const [id, rate] of Object.entries(params.rates)) {
      if (!(rate.price_lo > 0 && rate.price_lo <= rate.price_mid && rate.price_mid <= rate.price_hi)) {
        throw new Error(`请核对「${data.catalog[id]?.name || id}」的单价上下限。`);
      }
    }
    await request(path, { expected_version: data.expected_version, parameters: params });
    dialog.close();
    await onDone();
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

function renderDefaultMaterialsNotice(dialog, content) {
  const panel = node("section", null, "material-readonly-panel");
  const head = node("div", null, "material-readonly-head");
  head.append(node("strong", "默认路网只读基线保护"), node("span", "只读示范数据", "badge"));
  const body = node(
    "p",
    "「默认路网」保持七条高速公路实测基线与现行规范语料只读，以保障历史回溯与研究对照结果可复现，不支持直接挂载外部补充资料。",
  );
  const guide = node(
    "p",
    "如需上传项目级非结构化资料——包括 Word（DOCX，如《养护措施费用.docx》）、PDF、Markdown、TXT 及巡查图片（自动提取正文、表格与 macOS 图像 OCR 文字）——请点击左侧边栏「导入地区数据」创建地区项目，或在「当前项目」中切换至已导入的地区项目。",
  );
  const formats = node("div", null, "material-format-list");
  for (const label of ["DOCX 正文与表格提取", "PDF / Markdown / TXT", "巡查图片 macOS OCR", "登记后当前会话即时检索"]) {
    formats.append(node("span", label, "material-meta-item"));
  }
  panel.append(head, body, guide, formats);
  const footer = node("div", null, "dialog-actions");
  footer.append(button("关闭", () => dialog.close()));
  content.append(panel, footer);
}

export async function openMaterialsDialog(dialog, projectId) {
  const builtIn = !projectId || projectId === "road_kg_default";
  if (builtIn) {
    const content = dialogContent(dialog, "项目补充资料", "默认路网为只读示范数据，不支持挂载外部补充资料。");
    renderDefaultMaterialsNotice(dialog, content);
    return;
  }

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
  if (!topicEntries.length) topicEntries.push(["other", "其他地区资料"]);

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
    "支持 DOCX、PDF、Markdown、TXT 及常见图片，单次上限 100 MB；DOCX 表格与图片文字将自动提取。",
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
  noteInput.placeholder = "可补充适用桩号、来源口径或图片要点；若 PDF/图片无法识别正文，填写说明仍可保留原件。";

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
  const listHost = node("div", null, "material-list");
  library.append(libraryHead, listError, listHost);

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
      if (item.ocr) pills.append(node("span", "OCR", "badge material-ocr-pill"));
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
      meta.append(node("span", `${item.blocks ?? 0} 块`, "material-meta-item"));
      if (item.sha256) {
        const hash = node("span", item.sha256.slice(0, 8), "material-meta-item material-hash");
        hash.title = `SHA-256: ${item.sha256}`;
        meta.append(hash);
      }

      card.append(head, meta);

      if (item.hits?.length) {
        const visibleHits = query ? item.hits : item.hits.slice(0, 1);
        const hitsBox = node("div", null, query ? "material-hits" : "material-hits is-preview");
        for (const hit of visibleHits) {
          const hitRow = node("div", null, "material-hit");
          const hitHead = node("div", null, "material-hit-head");
          hitHead.append(node("span", hit.locator || (query ? "命中片段" : "正文预览"), "material-hit-locator"));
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
      const saved = await request(basePath, body);
      if (!dialog.open || !uploadForm.isConnected) return;
      fileInput.value = "";
      noteInput.value = "";
      const blockSummary = saved.blocks > 0
        ? `提取 ${saved.blocks} 块`
        : "提取 0 块，已按资料说明保留原件";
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
