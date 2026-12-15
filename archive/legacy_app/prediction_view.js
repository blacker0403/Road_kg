const indices = {
  pci_standard: "规范 PCI", rqi: "RQI", rdi: "RDI", pbi: "PBI", sri: "SRI", pqi: "PQI",
};
const modelLabels = {
  "M3+M1-Hybrid": "M3+M1-Hybrid（推荐融合）",
  "M3-KG-STMTN": "M3-KG-STMTN（知识时空网络）",
  "M1+K1": "M1+K1（本体增强树）",
  "M0a-Persistence": "M0a-Persistence（持续性基线）",
};
const yearLabels = {2024: "锁定测试对照", 2025: "最新前瞻预测", 2023: "验证集回测"};
const statuses = {
  applicable: "适用", not_applicable: "不适用", insufficient_information: "信息不足", conflict: "条件冲突",
};
const siteFields = {
  aggregate_type: "集料类型", structural_strength_adequate: "结构承载能力是否满足",
  treatment_thickness_cm: "处治厚度（cm）", untreated_heavy_deformation: "是否存在未处治的严重变形",
  aged_asphalt_content_pct: "旧沥青含量", aged_asphalt_penetration_01mm: "旧沥青针入度",
  distress_within_recycling_depth: "病害是否位于再生深度内", original_asphalt_thickness_mm: "原沥青层厚度（mm）",
  recycling_depth_mm: "再生深度（mm）", base_intact: "基层是否完好", elevation_constrained: "是否受标高限制",
};

function svgElement(name, attributes = {}, text) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  if (text !== undefined) element.textContent = text;
  return element;
}

function trajectoryChart(item) {
  const measured = item.observed_trajectory;
  const series = [
    {key: "pci_standard", label: "PCI", color: "#116f69", forecast: item.subindex_forecasts.pci_standard},
    {key: "pqi", label: "PQI", color: "#49679b", forecast: item.pqi_forecast},
  ].filter(({key, forecast}) => forecast || measured.some((row) => Number.isFinite(row[key])));
  const values = series.flatMap(({key, forecast}) => [
    ...measured.map((row) => row[key]), forecast?.p10, forecast?.p90,
  ]).filter(Number.isFinite);
  const min = Math.max(0, Math.floor((Math.min(...values) - 4) / 10) * 10);
  const max = Math.min(100, Math.ceil((Math.max(...values) + 3) / 10) * 10);
  const step = max - min > 50 ? 20 : max - min > 20 ? 10 : 5;
  const finalYear = Math.max(2025, item.target_year);
  const x = (year) => 52 + (year - 2020) * 574 / (finalYear - 2020);
  const y = (value) => 191 - (value - min) * 156 / (max - min);
  const svg = svgElement("svg", {
    class: "prediction-trajectory", viewBox: "0 0 680 220", role: "img",
    "aria-label": "历年实测 PCI 和 PQI 轨迹，菱形为下一年预测点值，竖线为 80% 共形区间",
  });
  svg.append(svgElement("text", {x: 12, y: 22, class: "trajectory-axis"}, "分"));
  for (let value = max; value >= min; value -= step) {
    svg.append(
      svgElement("line", {x1: 52, x2: 650, y1: y(value), y2: y(value), class: "trajectory-grid"}),
      svgElement("text", {x: 42, y: y(value) + 4, "text-anchor": "end", class: "trajectory-axis"}, value),
    );
  }
  for (let year = 2020; year <= finalYear; year++) {
    svg.append(svgElement("text", {x: x(year), y: 212, "text-anchor": "middle", class: "trajectory-axis"}, year));
  }
  svg.append(svgElement("line", {
    x1: x(item.target_year), x2: x(item.target_year), y1: 28, y2: 191, class: "trajectory-target",
  }));
  for (const {key, label, color, forecast} of series) {
    const points = measured.filter((row) => Number.isFinite(row[key]));
    const path = points.map((point, i) => {
      const command = points[i - 1]?.year + 1 === point.year ? "L" : "M";
      return [command, x(point.year), y(point[key])].join(" ");
    }).join(" ");
    svg.append(svgElement("path", {d: path, stroke: color, fill: "none", "stroke-width": 2}));
    for (const point of points) {
      const circle = svgElement("circle", {cx: x(point.year), cy: y(point[key]), r: 4, fill: color});
      circle.append(svgElement("title", {}, point.year + " 年实测 " + label + " " + point[key].toFixed(2)));
      svg.append(circle);
    }
    if (!forecast) continue;
    const cx = x(item.target_year) + (key === "pqi" ? 17 : 8);
    const cy = y(forecast.point);
    const bar = svgElement("g", {stroke: color, "stroke-width": 1.7});
    bar.append(svgElement("line", {x1: cx, x2: cx, y1: y(forecast.p10), y2: y(forecast.p90)}));
    for (const end of [forecast.p10, forecast.p90]) {
      bar.append(svgElement("line", {x1: cx - 3, x2: cx + 3, y1: y(end), y2: y(end)}));
    }
    bar.append(svgElement("rect", {x: cx - 4, y: cy - 4, width: 8, height: 8, fill: "white",
                                  transform: "rotate(45 " + cx + " " + cy + ")"}));
    bar.append(svgElement("title", {}, [
      item.target_year + " 年预测 " + label + " " + forecast.point.toFixed(2),
      "80% 共形区间 [" + forecast.p10.toFixed(2) + ", " + forecast.p90.toFixed(2) + "]",
    ].join(" · ")));
    svg.append(bar);
  }
  return svg;
}

export function initializePrediction({
  byId, create, request, timeScope, setStatus, fillChoices, table, fixed, stake,
  direction, linkedEvidence, ruleFieldNames,
}) {
  const form = byId("prediction-form");
  const annual = create("section", {className: "surface pad prediction-section"});
  form.before(annual);
  const sheet = document.createElement("link");
  sheet.rel = "stylesheet";
  sheet.href = new URL("./annual_plan.css", import.meta.url);
  annual.append(sheet);
  import("./annual_plan.js").then(({attachPlanReader}) => attachPlanReader(annual))
    .catch(() => { annual.textContent = "年度建议组件暂不可用。"; });
  const status = byId("prediction-status");
  const results = byId("prediction-results");
  const pager = byId("prediction-pager");
  const submit = form.querySelector('[type="submit"]');
  const controls = form.elements;
  const inputKeys = Object.keys(indices).filter((key) => key !== "pqi");
  const routeNames = new Map();
  const retrospective = {knowledge_time_mode: "retrospective"};
  let catalog;
  let pending = false;

  function legend(label, kind) {
    return create("span", {className: "prediction-legend-item prediction-legend-" + kind, text: label});
  }

  function rulesPanel(cards) {
    const panel = create("section", {className: "surface pad prediction-section"});
    panel.append(create("h3", {text: "归档实验 · 点值预筛（仅供对照，请以 v2 联合区间复核）"}));
    panel.append(create("p", {className: "small", text: cards[0].disclaimer}));
    const grid = create("div", {className: "prediction-rule-grid"});
    for (const card of cards) {
      const article = create("article", {className: "prediction-rule"});
      const header = create("div", {className: "prediction-row"});
      header.append(create("strong", {text: card.treatment_name}),
                    create("span", {className: "prediction-pill " + card.status, text: statuses[card.status]}));
      article.append(header);
      if (card.missing_fields.length) {
        const missing = card.missing_fields.map((key) => ruleFieldNames[key] ?? siteFields[key] ?? key);
        article.append(create("p", {className: "small", text: "待核实字段 · " + missing.join("、")}));
      }
      const evidence = create("div", {className: "prediction-rule-links"});
      for (const rule of card.matched_rules) {
        const source = create("div", {className: "prediction-rule-source"});
        source.append(create("span", {className: "small", text: rule.standard}),
                      linkedEvidence(rule.source_id, rule.locator, "查看规范原文", retrospective));
        evidence.append(source);
        if (rule.conflict_note) evidence.append(create("p", {className: "prediction-conflict small", text: rule.conflict_note}));
      }
      if (!card.matched_rules.length) {
        evidence.append(create("p", {className: "small", text: "该时间窗缺少已审核的可执行条款。"}));
      }
      article.append(evidence);
      grid.append(article);
    }
    panel.append(grid);
    return panel;
  }

  function provenancePanel(item) {
    const panel = create("details", {className: "surface pad prediction-section"});
    const {panel_row_id: id, source_record_ids: ids, case_prior_count: count, temporal_truncation: time} = item.provenance;
    panel.append(create("summary", {text: "因果截断信息与原始证据"}));
    const origin = time.as_of_year === 2025 ? "2025 运营快照" : "基准年检测快照（无次年对照）";
    const facts = [
      ["特征截至", time.as_of_year + " 年"], ["模型结果截至", time.model_latest_observed_outcome_year + " 年"],
      ["交通统计年", time.traffic_year ?? "缺测"], ["K2 异路线案例先验", count + " 条"],
      ["基准来源", id === null ? origin : "封存面板行 " + id],
      ["实际入档日期", time.availability_date_verified ? "经核实" : "缺少核实日期"],
    ];
    const list = create("dl", {className: "prediction-facts"});
    for (const [name, value] of facts) {
      const pair = create("div");
      pair.append(create("dt", {text: name}), create("dd", {text: value}));
      list.append(pair);
    }
    const sources = create("div", {className: "prediction-chips"});
    for (const source of ids) sources.append(linkedEvidence(source, null, source, retrospective));
    panel.append(list, sources);
    return panel;
  }

  function forecastCard(item, scope) {
    const card = create("article", {className: "prediction-result"});
    const summary = create("header", {className: "surface pad prediction-summary"});
    const labels = create("div", {className: "prediction-row"});
    const full = item.prediction_mode === "full_5";
    labels.append(
      create("span", {className: "prediction-pill " + (full ? "applicable" : "insufficient_information"), text: full
        ? "Full-5 五分项预测 + JTG 5210—2018 PQI 确定性合成"
        : item.is_overridden ? "PCI-Fallback 单指标降级" : "PCI-Fallback 单指标自动降级"}),
      create("span", {className: "prediction-pill", text: "v1 归档预测 · 未应用 v2 数据质量限制"}),
    );
    if (item.is_overridden) labels.append(create("span", {className: "prediction-pill conflict", text: "情景推演"}));
    const segment = [
      routeNames.get(item.route_id) ?? item.route_id, direction(item.direction_code), item.lane_code + " 车道",
      stake(item.start_stake_m) + "–" + stake(item.end_stake_m),
    ].join(" ");
    summary.append(labels, create("h2", {text: segment}), create("p", {className: "identifier", text: item.segment_id}));
    const context = [
      item.as_of_year + " → " + item.target_year, modelLabels[item.model] ?? item.model,
      item.is_structure_boundary_t ? "结构边界" : "",
    ].filter(Boolean).join(" · ");
    summary.append(create("p", {className: "prediction-window", text: context}));
    const warnings = item.triggered_warnings.map((key) => indices[key] + " < " + catalog.preventive_thresholds[key]);
    summary.append(create("p", {
      className: "prediction-alert" + (warnings.length ? " triggered" : ""),
      text: warnings.length ? "触发预防性预警 · " + warnings.join("、") : "可预测指标未触发预防性预警",
    }));
    if (!full) {
      const unavailable = item.unavailable_subindices.map((key) => indices[key]);
      summary.append(create("p", {className: "small", text: "基准输入缺项 · " + unavailable.join("、") + " · 仅供 PCI 趋势参考，未预警也不能排除养护需求。"}));
    }
    if (item.is_overridden) {
      const changed = inputKeys.filter((key) => item.base_year_inputs[key] !== item.base_year_observed[key]);
      summary.append(create("p", {className: "small", text: "情景输入 · " +
        (changed.map((key) => indices[key] + " " + (item.base_year_inputs[key] ?? "缺测")).join("、") || "沿用当前基准输入")}));
    }
    card.append(summary);

    const detail = create("section", {className: "surface pad prediction-section"});
    detail.append(create("h3", {text: "指标预测与实测对照"}));
    const forecasts = {...item.subindex_forecasts, ...(item.pqi_forecast && {pqi: item.pqi_forecast})};
    detail.append(table(Object.entries(forecasts).map(([key, value]) => ({key, ...value})), [
      ["指标", (row) => indices[row.key]],
      ["基准年实测", (row) => fixed(item.base_year_observed[row.key])],
      ["预测点值", (row) => fixed(row.point)],
      ["80% 共形区间 [P10, P90]", (row) => "[" + fixed(row.p10) + ", " + fixed(row.p90) + "]"],
      ["规范等级", "grade_cn"],
      ["预防性预警", (row) => row.preventive_warning === null ? "—" : row.preventive_warning ? "触发" : "未触发"],
      ["目标年实测对照 / 误差", (row) => {
        const observed = item.target_year_observed?.[row.key];
        if (!Number.isFinite(observed)) return "—";
        const error = row.point - observed;
        return fixed(observed) + " / " + (error >= 0 ? "+" : "") + fixed(error);
      }],
    ]));
    card.append(detail);
    const panel = create("details", {className: "surface pad prediction-section prediction-benchmark"});
    panel.append(create("summary", {text: "预测 v2 · 分位区间、规范初筛与五年规划"}));
    panel.addEventListener("toggle", async () => {
      if (!panel.open || panel.dataset.loaded) return;
      panel.dataset.loaded = "true";
      try {
        const {openPredictionPanel} = await import("./prediction_v2_panel.js");
        await openPredictionPanel(panel, item.segment_id, item.as_of_year, scope);
      } catch (error) {
        panel.append(create("p", {text: error.message, className: "small"}));
      }
    });
    card.append(panel);

    const trajectory = create("section", {className: "surface pad prediction-section"});
    trajectory.append(create("h3", {text: "历年实测与下一年预测轨迹"}));
    const key = create("div", {className: "prediction-row prediction-legend"});
    key.append(legend("PCI 实测", "pci"));
    if (item.observed_trajectory.some((row) => Number.isFinite(row.pqi))) key.append(legend("PQI 实测", "pqi"));
    key.append(legend("预测点值与 80% 共形区间", "forecast"));
    trajectory.append(key, trajectoryChart(item));
    card.append(trajectory);
    if (full && item.rule_preview.length) card.append(rulesPanel(item.rule_preview));
    card.append(provenancePanel(item));
    return card;
  }

  function benchmark(data) {
    const target = byId("prediction-benchmark-content");
    const groups = {unified_all_pci: "统一 PCI", full_5: "Full-5 合成 PQI", pci_fallback: "降级 PCI"};
    target.replaceChildren(table(data.locked_test_highlights, [
      ["评估口径", (row) => groups[row.mode]], ["模型", "model"], ["样本量", "n"],
      ["MAE", (row) => fixed(row.mae, 4)], ["RMSE", (row) => fixed(row.rmse, 4)],
      ["80% 经验覆盖率", (row) => (100 * row.picp_conformal).toFixed(2) + "%"],
    ]));
    const figures = create("div", {className: "prediction-figures"});
    for (const figure of data.figures) {
      const item = create("figure");
      const thumb = create("a");
      thumb.href = figure.formats.png;
      thumb.target = "_blank";
      thumb.rel = "noopener";
      const image = create("img");
      image.src = figure.formats.png;
      image.alt = figure.caption;
      image.loading = "lazy";
      thumb.append(image);
      const caption = create("figcaption", {className: "small", text: figure.caption});
      const formats = create("p", {className: "prediction-row"});
      for (const format of ["png", "pdf", "svg"]) {
        const link = create("a", {text: format.toUpperCase()});
        link.href = figure.formats[format];
        link.target = "_blank";
        link.rel = "noopener";
        formats.append(link);
      }
      item.append(thumb, caption, formats);
      figures.append(item);
    }
    target.append(figures);
  }

  async function predict(page = 1) {
    if (pending || !catalog) return;
    pending = true;
    submit.disabled = true;
    pager.hidden = true;
    results.replaceChildren();
    setStatus(status, "正在生成年度预测与溯源…");
    try {
      const overrides = {};
      for (const key of inputKeys) {
        if (controls[key + "_missing"]?.checked) overrides[key] = null;
        else if (controls[key].value !== "") overrides[key] = controls[key].valueAsNumber;
      }
      const text = controls.road.value.trim();
      const scope = timeScope();
      if (scope.as_of_date && scope.as_of_date < controls.as_of_year.value + "-12-31") {
        throw new Error("截至所选日期，基准年度尚未结束，无法使用年度预测快照。");
      }
      const response = await request("predict_performance", {
        ...scope, text, page, limit: 5, as_of_year: Number(controls.as_of_year.value),
        model: controls.model.value, ...(controls.force_mode.checked && {force_mode: "pci_fallback"}),
        ...(Object.keys(overrides).length && {overrides}),
      });
      setStatus(status, response.message ?? "", response.status === "ok" ? "info" : "warning");
      for (const item of response.data?.items ?? []) results.append(forecastCard(item, scope));
      if (response.page?.total > response.page?.limit) {
        const info = response.page;
        const previous = create("button", {className: "secondary", text: "上一页"});
        const next = create("button", {className: "secondary", text: "下一页"});
        previous.disabled = page === 1;
        next.disabled = !info.has_next;
        previous.addEventListener("click", () => predict(page - 1));
        next.addEventListener("click", () => predict(page + 1));
        pager.replaceChildren(previous, create("span", {text: "第 " + page + " 页 · 共 " + info.total + " 段"}), next);
        pager.hidden = false;
      }
    } catch (error) {
      setStatus(status, error.message, "warning");
    } finally {
      pending = false;
      submit.disabled = false;
    }
  }

  for (const key of inputKeys) {
    const field = create("div", {className: "prediction-override"});
    const label = create("label", {text: indices[key]});
    const input = create("input");
    Object.assign(input, {type: "number", name: key, min: "0", max: "100", step: "any", placeholder: "沿用实测"});
    label.append(input);
    field.append(label);
    if (key !== "pci_standard") {
      const missing = create("label", {className: "check"});
      const checkbox = create("input");
      Object.assign(checkbox, {type: "checkbox", name: key + "_missing"});
      checkbox.addEventListener("change", () => { input.disabled = checkbox.checked; });
      missing.append(checkbox, create("span", {text: "设为缺测"}));
      field.append(missing);
    }
    byId("prediction-overrides").append(field);
  }
  controls.preset.addEventListener("change", () => {
    if (controls.preset.value) controls.road.value = controls.preset.value;
    else controls.road.focus();
  });
  controls.road.addEventListener("input", () => {
    controls.preset.value = catalog?.sample_segments.some((sample) => sample.segment_id === controls.road.value)
      ? controls.road.value : "";
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    predict();
  });

  return {
    async activate() {
      if (catalog || pending) return;
      pending = true;
      setStatus(status, "正在读取预测目录…");
      try {
        const response = await request("prediction_catalog");
        if (response.status !== "ok") throw new Error(response.message || "预测制品暂不可用。");
        const data = response.data;
        for (const row of data.routes) routeNames.set(row.route_id, row.display_name);
        fillChoices(controls.preset, data.sample_segments, (row) => row.segment_id, (row) => row.label);
        const samples = byId("sample-segments");
        const known = new Set(Array.from(samples.options, (option) => option.value));
        fillChoices(samples, data.sample_segments.filter((sample) => !known.has(sample.segment_id)),
                    (row) => row.segment_id, (row) => row.label);
        const years = [...data.supported_base_years].sort((left, right) =>
          (left === data.default_base_year ? -1 : right === data.default_base_year ? 1 : right - left));
        fillChoices(controls.as_of_year, years, (year) => year,
                    (year) => year + " → " + (year + 1) + "（" + yearLabels[year] + "）");
        for (const model of data.supported_models) {
          const option = create("option", {text: modelLabels[model] ?? model});
          option.value = model;
          controls.model.append(option);
        }
        controls.as_of_year.value = data.default_base_year;
        controls.model.value = data.default_model;
        if (!controls.road.value && data.sample_segments.length) {
          controls.road.value = controls.preset.value = data.sample_segments[0].segment_id;
        }
        const comparison = byId("prediction-benchmark");
        comparison.addEventListener("toggle", () => {
          if (comparison.open) benchmark(data);
        }, {once: true});
        comparison.hidden = false;
        catalog = data;
        setStatus(status);
      } catch (error) {
        setStatus(status, error.message, "warning");
      } finally {
        pending = false;
        submit.disabled = !catalog;
      }
      if (catalog && controls.road.value && !byId("prediction").hidden) form.requestSubmit();
    },
  };
}
