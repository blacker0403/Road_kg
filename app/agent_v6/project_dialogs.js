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
