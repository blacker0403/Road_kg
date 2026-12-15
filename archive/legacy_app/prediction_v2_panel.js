// Loaded independently so older service entry points keep their existing prediction views.
const verdicts = {
  certain_trigger: ["确定触发限制", "not_applicable"],
  boundary_uncertain: ["跨越阈值", "insufficient_information"],
  certain_pass: ["本条通过", "applicable"],
  insufficient_data: ["信息不足", "insufficient_information"],
  rule_conflict: ["证据冲突", "conflict"],
  not_evaluated: ["未评估", ""],
};
const recommendations = {
  met: ["符合建议", "applicable"],
  not_met: ["偏离建议 · 请复核", "insufficient_information"],
  boundary_uncertain: ["建议阈值待复核", "insufficient_information"],
  insufficient_data: ["建议项资料不足", "insufficient_information"],
  not_applicable: ["建议项不适用", ""],
};
const flags = {
  cold_start_unit: "冷启动单元", age_extrapolation: "模型年龄外推",
  traffic_extrapolation: "交通量超出支持域", traffic_missing: "交通量缺测",
};
const number = (value) => Number.isFinite(value) ? value.toFixed(2) : "—";
const percent = (value) => Number.isFinite(value) ? number(value * 100) + "%" : "—";
const range = (lo, hi) => number(lo) + " – " + number(hi);

function element(tag, text = "", className = "") {
  const result = document.createElement(tag);
  result.textContent = text;
  result.className = className;
  return result;
}

function badge(status, labels = verdicts) {
  const [label, style] = labels[status] ?? [status, "insufficient_information"];
  const pill = element("span", label, "prediction-pill " + style);
  pill.title = status;
  return pill;
}

function table(headers, rows) {
  const wrapper = element("div", "", "table-wrap");
  const grid = document.createElement("table");
  const header = grid.createTHead().insertRow();
  for (const label of headers) header.append(element("th", label));
  const body = grid.createTBody();
  for (const cells of rows) {
    const row = body.insertRow();
    for (const cell of cells) row.insertCell().append(cell);
  }
  wrapper.append(grid);
  return wrapper;
}

async function getData(path, body) {
  const response = await fetch("/api/v2/" + path, body ? {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  } : {});
  if (!response.ok) throw new Error("v2 数据暂不可用，请检查统一服务入口和本地制品。");
  return response.json();
}

function renderForecast(target, item) {
  const labels = element("div", "", "prediction-row");
  labels.append(badge(item.normative_status));
  if (item.recommendation_status && item.recommendation_status !== "not_applicable") {
    labels.append(badge(item.recommendation_status, recommendations));
  }
  for (const [key, label] of Object.entries(flags)) if (item[key]) labels.append(badge(label));
  const year = item.as_of_year === 2024 ? " · 解封后探索性复核" : "";
  target.replaceChildren(element("h3", item.as_of_year + " → " + item.target_year + year), labels,
    element("p", "模型年龄 " + item.model_age_years + " 年，按路线通车年推算，施工年龄未经核实。", "small"));
  if (item.pqi_risk_status === "unavailable_pci_only") {
    target.append(element("p", "仅供 PCI 趋势参考，不能据未预警排除养护需求。PQI 不可用，暂停工法预筛。", "prediction-alert triggered"));
  }
  const rows = [];
  for (const key of ["pci_standard", "rqi", "rdi", "pbi", "sri", "pqi"]) {
    const b = item.model_predictions[key];
    if (b) rows.push([key === "pci_standard" ? "标准 PCI" : key.toUpperCase(), number(b.point),
      range(b.raw_p10, b.raw_p90), range(b.conformal_lo, b.conformal_hi),
      b.joint_lo == null ? "—" : range(b.joint_lo, b.joint_hi)]);
  }
  target.append(table(["指标", "点预测", "原始分位数 P10 – P90", "边际区间", "五项联合区间（预筛用）"], rows));
  if (item.rules.length) {
    target.append(element("h3", "条款核查"), table(["规范与条款", "初筛结果", "需核实字段"],
      item.rules.map((rule) => [rule.standard_code + " · " + rule.clause,
        rule.modality === "recommendation" && rule.verdict !== "rule_conflict"
          ? badge(rule.recommendation_status, recommendations) : badge(rule.verdict),
        rule.checks.filter((c) => ["unknown", "boundary", "conflict"].includes(c.state))
          .map((c) => c.field).join("、") || "—"])));
  }
  if (item.field_inspection_checklist.length) {
    const list = element("ul");
    for (const check of item.field_inspection_checklist) list.append(element("li", check));
    target.append(element("h3", "现场复核清单"), list);
  }
}

function renderEnvelope(target, rows) {
  if (!rows.length) return target.replaceChildren(element("p", "该单元无 2025 年规划起点。"));
  const model = element("select");
  model.setAttribute("aria-label", "规划模型");
  const scenario = element("select");
  scenario.setAttribute("aria-label", "重车增长情景");
  for (const name of new Set(rows.map((r) => r.model))) model.add(new Option(name, name));
  model.value = "InflatedOrdinalAnchor";
  for (const [name, label] of Object.entries({baseline: "基准 0%", low: "低 0%", medium: "中 3%", high: "高 5%"})) {
    scenario.add(new Option(label, name));
  }
  const controls = element("div", "", "prediction-row");
  controls.append(model, scenario);
  const output = element("div");
  function draw() {
    const selected = rows.filter((r) => r.model === model.value && r.scenario === scenario.value);
    const body = selected.map((row) => {
      const all = rows.filter((r) => r.target_year === row.target_year).map((r) => r.pci_standard);
      const risk = row.pqi_risk_status === "unavailable_pci_only" ? "不可用" : percent(row.prob_pqi_lt90);
      const alerts = element("div", "", "prediction-row");
      for (const [k, label] of Object.entries(flags)) if (row[k]) alerts.append(badge(label));
      return [row.target_year, number(row.pci_standard), range(Math.min(...all), Math.max(...all)),
        percent(row.prob_pci_lt90), number(row.pqi), risk, alerts];
    });
    output.replaceChildren(table(["年份", "PCI", "PCI 情景范围", "PCI < 90", "PQI", "PQI < 90 概率", "支持域"], body));
  }
  controls.addEventListener("change", draw);
  target.replaceChildren(element("h3", "2026–2030 规划情景"), controls,
    element("p", "范围取各模型及重车增长情景的最小、最大值。降级单元仅供 PCI 趋势参考。", "small"), output);
  draw();
}

export async function openPredictionPanel(panel, segment, year, scope) {
  if (scope.knowledge_time_mode === "strict_as_of") {
    panel.append(element("p", "缺少资料入档凭据，严格历史模式不提供预测和规划情景。"));
    return;
  }
  const time = {...scope, knowledge_time_mode: year === 2025 ? "operational_forecast" : "retrospective"};
  panel.insertAdjacentHTML("beforeend", `
            <p class="small">采用归档输入，不沿用上方自定义情景。预测仅供复核，不能代替现场检测或施工决策。</p>
            <div class="prediction-row">
              <label>初筛工法 <select name="treatment"></select></label>
              <label>养护阶段
                <select name="stage">
                  <option value="">待核实</option>
                  <option value="preventive">预防养护</option>
                  <option value="general_maintenance">一般养护</option>
                  <option value="functional_rehab">功能性修复</option>
                  <option value="structural_rehab">结构性修复</option>
                </select>
              </label>
            </div>
            <div data-forecast role="status"></div>
            <div data-envelope></div>
  `);
  const target = panel.querySelector("[data-forecast]");
  const envelope = panel.querySelector("[data-envelope]");
  const treatment = panel.querySelector('[name="treatment"]');
  const stage = panel.querySelector('[name="stage"]');
  let revision = 0;
  async function refresh() {
    const current = ++revision;
    target.textContent = "正在读取预测与条款…";
    try {
      const data = await getData("prediction/query", {...time, segment_id: segment, as_of_year: year,
        treatment_id: treatment.value, maintenance_stage: stage.value || null});
      if (current !== revision) return;
      if (data.items.length) renderForecast(target, data.items[0]);
      else target.textContent = data.data_quality?.message || "该基准年没有可用预测。";
    } catch (error) {
      if (current === revision) target.textContent = error.message;
    }
  }
  try {
    const health = await getData("health");
    if (health.decision_contract !== "s1") throw new Error("当前为归档服务，请使用新版统一入口进行预筛。");
    for (const [id, name] of Object.entries(health.treatments)) treatment.add(new Option(name, id));
    treatment.value = "TRT_MICRO_SURFACING";
    treatment.addEventListener("change", refresh);
    stage.addEventListener("change", refresh);
    refresh();
    if (year === 2025) {
      const params = new URLSearchParams({...time, segment_id: segment});
      renderEnvelope(envelope, (await getData("envelope/2026_2030?" + params)).items);
    } else {
      envelope.textContent = "历史回顾不调用 2025 年运营起点的五年情景。";
    }
  } catch (error) {
    envelope.textContent = error.message;
  }
}
