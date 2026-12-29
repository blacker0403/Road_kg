// Everything read from the local evidence store is text, including workbook headers.
export const panelLabels = {
  inventory_measured: "实测与追溯",
  normative_docs: "规范与资料",
  historical_cases: "历史案例",
  screening_voi: "筛查与补测",
  forecast: "性能预测",
  plan_compare: "方案比较",
  governance_ops: "治理与作业",
  review_trace: "审校轨迹",
};

export const artifactLabels = {
  inventory: "来源清单", measured_query: "实测记录", cell_trace: "原格核验",
  normative_refs: "规范条款", project_documents: "项目资料", historical_cases: "代表案例",
  readiness: "数据就绪度", screening: "工法筛查", forecast: "预测轨迹", plan: "施工方案",
  scenario_plan: "情景方案", comparison: "情景差分", project_memory: "工程备注",
  subagent_report: "委托报告", review_report: "审校报告", background_job: "后台作业",
};

const states = {
  observed: "已观测", observed_zero: "实测零", missing_not_tested: "未检测", not_provided: "未提供",
  non_asphalt_excluded: "排除非沥青", quality_blocked_excluded: "质量隔离", conflict: "有冲突",
  not_available_at_origin: "起报时不可用", missing_baseline: "缺少基期 PCI", no: "非候选", yes: "候选",
  routine_monitoring: "常规监测", preventive_candidate: "预防养护候选", rehab_review_queue: "修复复核",
  verify_baseline: "基期待核", fallback_low_pci_inspection_queue: "低 PCI 复查",
  screenable: "可初筛", pending_verification: "待核验", field_verification: "现场核验",
  verify_pricing: "待核计价", price_comparison: "可比较单价", confirmed: "已确认",
  rejected: "已驳回", proposed: "待确认", approved: "已批准", expired: "已过期",
  input_received: "已补充", superseded: "已替代", archived: "已归档", pending: "待确认",
  running: "运行中", queued: "排队中", completed: "已完成", cancelled: "已取消", failed: "失败",
  interrupted_recoverable: "已中断", full_forecast: "全网预测", network_screening: "路网筛查",
  engineering_note: "工程备注", confirmed_field_definition: "核定字段", annual_budget_cap: "预算上限",
  custom_unit_price: "工法报价", performance_target: "考核目标", rejected_treatment: "工法排除记录",
  ambiguous_baseline: "同年检测值待核", no_adjacent_pair: "没有同址相邻年实测", no_model_support: "模型支持不足",
  metric_mismatch: "指标口径不符", score_units_gap: "实测评分未覆盖全部单元",
  projected_units_gap: "预测未覆盖全部单元", strategy_mismatch: "策略口径不符",
  strategy_unavailable: "当前策略不可用", no_eligible_sections: "当前无可排施工段", planning_gap: "需求待补充",
  annual_only: "仅支持年度方案", original_unavailable: "原件暂不可核对",
  delivery_reviewer: "交付审校", evidence_auditor: "证据核查",
  normative_case_analyst: "规范与案例分析", UP: "上行", DOWN: "下行",
  target_inversion: "按目标反算资金", gradient_remediation: "梯度治差", unified_milp: "多期连片优化",
  quality: "质量优先", performance: "性能优先", economy: "经济优先", service: "服务优先",
  net_benefit: "净效益优先", low_carbon: "低碳优先", multi_scenario_plan: "多情景方案",
  partial: "部分完成", complete: "完整", empty: "无结果",
};
const tableRoles = {
  inspection: "主检测表",
  inspection_append: "追加年度检测表",
  traffic: "路面交通流量表",
  structure: "路面结构信息表",
  section: "路段基础信息表",
  distress_detail: "病害明细表",
  maintenance_history: "建养历史台账表",
  environment: "自然环境数据表",
};
const tableRoleLabel = (role) => {
  const raw = unwrapUntrusted(role);
  return Object.hasOwn(tableRoles, raw) ? tableRoles[raw] : (raw || "—");
};
const status = (key) => Object.hasOwn(states, key) ? states[key] : key;
const numeric = (value) => typeof value === "number" && Number.isFinite(value);
const fmt = (value, places = 2) => numeric(value)
  ? value.toLocaleString("zh-CN", { maximumFractionDigits: places })
  : value ?? "—";
const money = (value) => numeric(value) ? `¥${fmt(value)}` : "待核";
const area = (value) => numeric(value) ? `${fmt(value)} m²` : "待核";
const list = (values) => (values || []).map(unwrapUntrusted).join("、");
const metrics = (receipt) => receipt?.artifact?.key_metrics || receipt?.metrics || {};

export function unwrapUntrusted(value) {
  if (value == null) return "";
  if (typeof value === "object") return JSON.stringify(value);
  const text = String(value);
  const match = text.match(/^<untrusted_source\b[^>]*>([\s\S]*)<\/untrusted_source>$/i);
  if (!match) return text;
  // Decode the single html.escape pass made by the host. Never parse source text as HTML.
  const entities = { amp: "&", quot: '"', lt: "<", gt: ">", apos: "'", "#x27": "'", "#39": "'" };
  return match[1].replace(/&(amp|quot|lt|gt|apos|#x27|#39);/g, (_, name) => entities[name]);
}

export function selectedTurn(snapshot) {
  const turns = snapshot?.turns || [];
  return snapshot?.selected_turn == null
    ? turns.at(-1)
    : turns.find((turn) => turn.turn === snapshot.selected_turn);
}

export function turnArtifacts(turn) {
  if (!turn) return [];
  const cited = new Set([...(turn.deliverables || []), ...(turn.validated_artifact_ids || [])]);
  const artifacts = new Map();
  for (const receipt of turn.receipts) {
    const id = receipt.artifact_id;
    if (!id || receipt.ok === false) continue;
    const source = receipt.artifact?.created_turn;
    if (source != null && source !== turn.turn && !(source < turn.turn && cited.has(id))) continue;
    const prior = artifacts.get(id);
    // Keep the first display position, but prefer the producer to a page inspection.
    if (!prior || (prior.tool_name === "inspect_artifact" && receipt.tool_name !== "inspect_artifact")) {
      artifacts.set(id, receipt);
    }
  }
  return [...artifacts.values()];
}

export function sourceLabel(turn, receipt) {
  const source = receipt.artifact?.created_turn;
  return source != null && source < turn.turn ? `沿用第 ${source} 轮` : "";
}

export function findArtifact(snapshot, kind) {
  const matches = turnArtifacts(selectedTurn(snapshot)).filter((r) => r.artifact_kind === kind);
  return matches.find((r) => r.artifact_id === snapshot.focusArtifactId) || matches[0] || null;
}

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = unwrapUntrusted(text);
  if (className) node.className = className;
  return node;
}

function button(label, run, className = "action-button secondary") {
  const control = el("button", label, className);
  control.type = "button";
  control.addEventListener("click", run);
  return control;
}

function heading(title, subtitle) {
  const fragment = document.createDocumentFragment();
  fragment.append(el("h2", title, "panel-title"), el("p", subtitle, "panel-subtitle"));
  return fragment;
}

function notice(text) {
  return el("p", text, "notice");
}

function badge(text, tone = "") {
  return el("span", text, `badge ${tone}`);
}

function kpis(items) {
  const grid = el("div", null, "kpi-grid");
  for (const [title, value, note] of items) {
    const card = el("div", null, "kpi");
    card.append(el("span", title), el("strong", value ?? "待核"));
    if (note) card.append(el("small", note, "muted"));
    grid.append(card);
  }
  return grid;
}

function table(rows, columns, variant = "") {
  const wrap = el("div", null, "table-wrap");
  const grid = el("table", null, variant ? `data-table ${variant}` : "data-table");
  const header = grid.createTHead().insertRow();
  for (const [, label] of columns) {
    const th = el("th", label);
    th.scope = "col";
    header.append(th);
  }
  const body = grid.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const [key] of columns) {
      const value = typeof key === "function" ? key(row) : row[key];
      const cell = tr.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = unwrapUntrusted(value) || "—";
    }
  }
  wrap.append(grid);
  return wrap;
}

function details(title, ...content) {
  const node = el("details", null, "detail-block");
  node.append(el("summary", title), ...content);
  return node;
}

const evidenceRegions = {
  approved_normative: "已审规范",
  verbatim_verified_pending_human_signoff: "逐字核验 · 待人工签认",
  quarantined: "隔离区",
};
const trackNames = {
  gd_hybrid_f0_v3_5: "Hybrid-F0 时空混合模型", hybrid_f0: "Hybrid-F0 时空混合模型",
  gd_b3_linear_v3_5: "B3 线性分位数模型", b3_linear: "B3 线性分位数模型",
  gd_b4_lgbm_v3_5: "B4 分解式 LightGBM", b4_lgbm: "B4 分解式 LightGBM",
  annual_v3_3: "年度观测预警",
  appendix_c_modified_s_age: "路龄修正 S",
  mechanistic_multi_index_v3_3: "机理多指标",
  regional_three_state_v3_4: "本地自适应三态分布",
  regional_three_state_lite_v3_4: "本地轻量三态分布",
  zero_shot_transfer_v3_4: "跨路网冷启动参考",
  regional_markov: "本地马尔可夫链",
  regional_stratified: "混龄分层修正 S / 马尔可夫",
  appendix_c_exponential: "附录 C 负指数",
  regional_persistence: "单年持平初筛",
};
const forecastLabels = {
  L0_seed_frozen: "内置演示路网",
  L1_cold_start: "单年资料初筛",
  L2_two_year_local: "本地双年实测",
  L3_multi_year_adaptive: "多年自适应预测",
  frozen: "冻结特征",
  tier_0_minimal: "特征 0 · 最小集",
  tier_1_base: "特征 1 · 基础",
  tier_2_engineering: "特征 2 · 工程",
  tier_3_rich_knowledge: "特征 3 · 多源知识",
  clustered_asymmetric_cqr: "分簇非对称 CQR 校准",
  temporal_only_asymmetric_cqr: "跨年非对称 CQR 校准",
  single_cycle_spatial_cqr: "单周期空间 CQR 校准",
  HIGH_UNSEEN_ROUTE_MODE: "未见路网 · 高不确定性",
  LOW_SUPPORT: "同类样本较少",
  COVARIATE_SHIFT: "特征分布偏移",
};
const percent = (v) => numeric(v) ? `${fmt(v * 100)}%` : "待核";
const range = (lo, hi) => `[${fmt(lo)}, ${fmt(hi)}]`;

export function renderResearchSummary(root, summary) {
  const { knowledge: k, prediction: p, decision: d } = summary;
  root.replaceChildren(notice("研究快照采用参考价，需工程复核，不构成行政审批。"));
  const knowledge = el("section", null, "research-block");
  const regionRows = Object.entries(k.evidence_regions).flatMap(([kind, group]) =>
    Object.entries(group.counts).map(([region, count]) => ({
      kind: ({preventive: "预防养护", rehab: "修复养护"})[kind] || kind, region, count, pairs: group.pairs,
    })));
  knowledge.append(el("h3", "K4.2 · 规范与工法证据分区"),
    kpis(Object.entries(evidenceRegions).map(([key, title]) => [title, fmt(k.by_retrieval_tier[key])])),
    el("p", `共 ${fmt(k.total)} 条，逐字匹配 ${fmt(k.verbatim_matched)} 条，失配 ${fmt(k.mismatches)} 条。隔离区不参与检索。`, "muted"),
    table(regionRows, [["kind", "筛查类型"], ["region", "证据分区"],
      [(r) => fmt(r.count), "单元与工法配对数"], [(r) => percent(r.count / r.pairs), "组内占比"]]));
  const forecast = el("section", null, "research-block");
  forecast.append(el("h3", "P3.3 · 双轨衰减与 Copula 联合风险"),
    el("p", "首年 PCI 均值按年度观测预警和未养护自然衰减分别展示，两轨不拼接。"),
    table(p.dual_track, [["target_year", "年份"], [(r) => trackNames[r.model] || r.model, "自然衰减模型"],
      [(r) => fmt(r.annual_mean), "观测轨"], [(r) => fmt(r.natural_mean), "自然轨"], [(r) => fmt(r.mean_gap), "自然 − 观测"]]),
    el("p", `${p.copula} · ${p.joint_event}`, "muted"),
    el("p", `联合风险覆盖 ${fmt(p.joint_n)} 个单元，${fmt(p.pci_fallback)} 个仅支持 PCI。子集一致性修正 ${fmt(p.joint_adjusted_n)} 个。`));
  const decision = el("section", null, "research-block");
  decision.append(el("h3", "D4 · 五年动态 MILP"),
    kpis([["参考预算", money(d.budget_yuan)], ["计划支出", money(d.spend_yuan)],
      ["施工段", fmt(d.sections), `${d.solver_status} · gap ${percent(d.mip_gap)}`]]),
    el("h4", "JTG 5110 · 全网 KPI 的 Manski 界限"),
    table(d.jtg5110_manski_bounds, [["year", "年份"], [(r) => money(d.annual_spend[r.year - p.as_of_year - 1]), "年度支出"],
      [(r) => range(r.excellent_pct_lo, r.excellent_pct_hi), "优等率 (%)"],
      [(r) => range(r.mean_pqi_lo, r.mean_pqi_hi), "平均 PQI"],
      [(r) => [r.excellent_pct_status, r.mean_pqi_status].map(kpiStatus).join(" / "), "优等率 / PQI"]]),
    el("h4", "Minimax 与 CVaR 后悔值"),
    table(d.regret, [["strategy", "策略"], [(r) => money(r.worst_regret_yuan), "最大后悔值"],
      [(r) => money(r.cvar_regret_yuan), "CVaR"], [(r) => percent(r.alpha), "置信水平"]]),
    el("h4", `完全信息价值 EVPI　${money(d.evpi_yuan)}`),
    el("p", "EVSI 基于假设的补测信号计算，净价值扣除补测成本。", "muted"),
    table(d.evsi_packages, [["package_id", "补测组合"], [(r) => money(r.evsi_yuan), "样本信息价值 EVSI"],
      [(r) => money(r.net_value_yuan), "净价值"]]));
  root.append(knowledge, forecast, decision);
}

function kpiStatus(value) {
  return ({ undetermined: "待判定", pass: "达标", fail: "未达标" })[value] ?? value;
}

// All pages, including the first preview, are rendered through the same row builder.
function paged(root, artifact, api, draw, { search = true, sort = [], scenarios = [], forecast, refresh, pending } = {}) {
  if (!artifact) {
    root.append(notice("本轮没有可查阅的明细。"));
    return;
  }
  const controls = el("div", null, "page-controls");
  const host = el("div");
  const label = el("span", null, "page-label");
  const prev = button("上一页", () => loadPage(offset - size));
  const next = button("下一页", () => loadPage(offset + size));
  const input = el("input");
  input.type = "search";
  input.placeholder = "搜索路线、路段或状态";
  input.setAttribute("aria-label", "搜索成果明细");
  const order = el("select");
  order.setAttribute("aria-label", "明细排序");
  order.append(new Option("原始顺序", ""));
  for (const [key, name] of sort) {
    order.append(new Option(`${name}升序`, key), new Option(`${name}降序`, `-${key}`));
  }
  let offset = 0;
  let query = "";
  let revision = 0;
  const size = 15;
  const apply = () => {
    query = input.value.trim();
    loadPage(0);
  };
  const go = button("搜索", apply);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) apply();
  });
  order.addEventListener("change", apply);
  const scenario = el("select");
  if (scenarios.length) {
    scenario.setAttribute("aria-label", "按方案情景筛选");
    scenario.append(new Option("全部情景", ""));
    for (const name of scenarios) scenario.append(new Option(status(name), name));
    scenario.addEventListener("change", apply);
    controls.append(scenario);
  }
  const forecastParams = forecast?.horizon_years && forecastControls(controls, apply, order, forecast);
  if (search) controls.append(input, go);
  if (sort.length) controls.append(order);
  controls.append(prev, next, label);
  root.append(controls, host);
  function show(rows, total, view) {
    refresh?.(view);
    host.replaceChildren();
    prev.disabled = offset <= 0;
    next.disabled = offset + size >= total;
    const page = total ? Math.floor(offset / size) + 1 : 0;
    label.textContent = `第 ${page} / ${Math.ceil(total / size)} 页 · 共 ${fmt(total)} 行`;
    if (rows.length) draw(host, rows);
    else host.append(notice(query || view?.filtered ? "没有匹配的记录，请调整搜索条件。" : "成果未返回明细。"));
  }
  async function loadPage(start) {
    const request = ++revision;
    pending?.();
    host.setAttribute("aria-busy", "true");
    prev.disabled = next.disabled = true;
    host.replaceChildren();
    label.textContent = "读取本地成果…";
    try {
      const params = { offset: Math.max(0, start), limit: size, q: query };
      if (scenario.value) params.scenario = scenario.value;
      if (order.value) {
        params.sort_by = order.value.replace(/^-/, "");
        params.descending = order.value.startsWith("-");
      }
      if (forecastParams) forecastParams(params);
      const page = await api.artifactPage(artifact.artifact_id, params);
      if (request !== revision) return;
      offset = page.offset;
      show(page.rows, page.total, page.forecast_view);
    } catch (error) {
      if (request === revision) {
        label.textContent = error.message;
        host.replaceChildren(button("重试读取", () => loadPage(start)));
      }
    } finally {
      if (request === revision) host.removeAttribute("aria-busy");
    }
  }
  show(artifact.l2_preview || [], artifact.l2_rows ?? artifact.l2_preview?.length ?? 0);
}

function traceResult(result) {
  const row = result?.rows?.[0];
  const box = el("div", null, "trace-result");
  if (!row) return el("span", result.reason || "该行暂无可核验原格", "muted");
  box.append(badge(row.verified ? "核验通过" : "待核", row.verified ? "" : "warn"));
  box.append(el("div", [row.file, row.sheet, row.cell, row.raw_value].map((v) => unwrapUntrusted(v) || "—").join(" / ")));
  if (row.mismatch_reason) box.append(el("small", row.mismatch_reason));
  return box;
}

function renderMeasuredRows(host, rows, artifactId, api) {
  function trace(row) {
    if (!row.fact_id && !row.row_key) return "汇总行";
    const cell = el("div");
    const control = button("追溯原格", async () => {
      control.disabled = true;
      control.textContent = "核验中…";
      try {
        const result = await api.trace(artifactId, row.artifact_row_index);
        cell.replaceChildren(traceResult(result));
      } catch (error) {
        control.disabled = false;
        control.textContent = "重试核验";
        cell.replaceChildren(control, el("span", error.message, "muted"));
      }
    }, "trace-button");
    cell.append(control);
    return cell;
  }
  host.append(table(rows, [
    [(r) => r.route_name ? routeLabel(r) : [r.section, r.route].filter(Boolean).join(" / "), "路线"],
    ["year", "年份"], ["segment_id", "路段"],
    [(r) => r.value == null ? "—" : `${r.metric || ""} ${fmt(r.value)}`, "实测值"],
    [(r) => status(r.quality_blocked ? "quality_blocked_excluded" : r.state), "状态"],
    [trace, "原格核验"],
  ], "measured-table"));
}

export function groupedColumns(groupBy) {
  const labels = {
    route: "路线", route_name: "管养分段", section: "管理区段", direction: "方向", lane: "车道", year: "年份",
    segment_id: "路段", state: "状态", metric: "指标", score_version: "评分口径",
  };
  const keys = [...new Set([...groupBy, "metric", "score_version"])];
  const columns = keys.map((key) => [(row) => status(row[key]), labels[key] || key]);
  const counts = (row) => Object.entries(row.state_counts || {})
    .map(([key, n]) => `${status(key)} ${fmt(n)}`).join(" · ");
  return [
    ...columns, ["count", "有效数"], ["total", "总数"], ["missing", "缺测数"],
    [(r) => fmt(r.mean, 4), "均值"], [(r) => fmt(r.min), "最小值"], [(r) => fmt(r.max), "最大值"],
    [counts, "状态分布"],
  ];
}

const riskLabels = {
  freeze_thaw: "冻融", high_rainfall: "高降雨", soft_subgrade: "软土路基", hydrology_risk: "水文风险",
};

function renderFieldCues(root, evidence) {
  const diagnosis = evidence.distress_diagnosis && typeof evidence.distress_diagnosis === "object"
    ? evidence.distress_diagnosis : evidence;
  const cues = [];
  if (diagnosis.has_alligator_crack) cues.push("龟裂");
  if (diagnosis.has_patch_trace) cues.push("修补痕迹");
  if (diagnosis.requires_pretreatment) cues.push("非修补病害需预处理");
  if (diagnosis.requires_dual_point_coring) cues.push("龟裂处需双点取芯");
  const risks = Array.isArray(evidence.environment_risk_tags) ? evidence.environment_risk_tags : [];
  if (!cues.length && !risks.length) return;
  const box = el("section", null, "field-cues");
  const group = (label, tags) => {
    const line = el("div", null, "supplemental-chips");
    line.append(el("strong", label), ...tags.map((tag) => badge(tag, "warn")));
    box.append(line);
  };
  if (cues.length) group("病害核查", cues);
  if (risks.length) group("环境风险提示", risks.map((tag) => Object.hasOwn(riskLabels, tag) ? riskLabels[tag] : tag));
  root.append(box);
}

const conflictNames = {
  direction_label_conflict: "方向标注冲突",
  structure_thickness_conflict: "结构层厚度冲突",
  maintenance_event_year_conflict: "养护事件年份冲突",
  traffic_volume_extreme_outlier: "交通量极端异常",
  indicator_out_of_range: "指标超出范围",
  supplemental_field_conflict: "附表字段冲突",
  supplemental_boundary_ambiguous: "附表边界待核对",
};

export function conflictLabels(summary) {
  const counts = summary?.by_category || {};
  return Object.keys(conflictNames)
    .filter((key) => Number.isSafeInteger(counts[key]) && counts[key] > 0)
    .sort((a, b) => counts[b] - counts[a])
    .map((key) => `${conflictNames[key]} ${fmt(counts[key], 0)} 项`);
}

function renderInventory(root, snapshot, api) {
  const inventory = findArtifact(snapshot, "inventory");
  const measured = findArtifact(snapshot, "measured_query");
  const trace = findArtifact(snapshot, "cell_trace");
  const focus = snapshot.focusArtifactId;
  const sourceFirst = inventory && (!measured || focus === inventory.artifact_id);
  const m = metrics(sourceFirst ? inventory : measured || inventory);
  const counts = m.state_counts || {};
  root.append(heading("实测覆盖与原格核验", "按检测年份和原始粒度核对。空项、实测零和质量隔离分别统计。"));
  if (m.record_count != null) {
    root.append(kpis([
      ["记录总数", fmt(m.record_count)], ["已观测", fmt(counts.observed)], ["实测零", fmt(counts.observed_zero)],
      ["未检测", fmt(counts.missing_not_tested)], ["未提供", fmt(counts.not_provided)], ["实测记录冲突", fmt(counts.conflict)],
      ["质量隔离", fmt(counts.quality_blocked_excluded)], ["排除非沥青", fmt(counts.non_asphalt_excluded)],
      m.total_segments != null ? ["路段总数", fmt(m.total_segments)] : ["有效均值", fmt(m.mean)],
    ]));
  }
  const inventoryMetrics = metrics(inventory);
  measuredSummary(root, m);
  const conflicts = inventoryMetrics.data_conflicts_summary;
  if (Number.isSafeInteger(conflicts?.total_count) && conflicts.total_count > 0) {
    const box = el("section", null, "supplemental-summary");
    const head = el("div", null, "supplemental-summary-head");
    const scope = conflicts.scoped_to_route ? "所选路线" : "全项目";
    head.append(el("strong", "数据冲突待核对分类"), badge(`${scope} ${fmt(conflicts.total_count, 0)} 项`, "warn"));
    const chips = el("div", null, "supplemental-chips");
    for (const text of conflictLabels(conflicts)) chips.append(el("span", text, "supplemental-chip"));
    box.append(head, chips.children.length ? chips : el("span", "暂无分类明细"));
    root.append(box);
  }
  const st = m.supplemental_tables || inventoryMetrics.supplemental_tables;
  if (st && (st.active_table_count || st.appended_source_count || st.conflict_count || st.ambiguous_count)) {
    const box = el("section", null, "supplemental-summary");
    const head = el("div", null, "supplemental-summary-head");
    head.append(el("strong", "结构化附表与多年度覆盖"));
    const countPills = el("div", null, "supplemental-pills");
    if ((st.active_table_count || 0) > 0) {
      countPills.append(badge(`附表 ${fmt(st.active_table_count, 0)} 份`));
    }
    if ((st.appended_source_count || 0) > 0) {
      countPills.append(badge(`追加检测 ${fmt(st.appended_source_count, 0)} 份`));
    }
    head.append(countPills);
    const chips = el("div", null, "supplemental-chips");
    const rolesPresent = Array.isArray(st.roles_present) ? st.roles_present : [];
    for (const [role, label] of [
      ["traffic", "交通流量"], ["structure", "路面结构"], ["section", "路段信息"],
      ["distress_detail", "病害明细"], ["maintenance_history", "建养历史"], ["environment", "自然环境"],
    ]) {
      const count = st[`${role === "distress_detail" ? "distress" : role}_matched_rows`];
      if (rolesPresent.includes(role) || count > 0) {
        chips.append(el("span", `${label}匹配 ${fmt(count, 0)} 行`, "supplemental-chip"));
      }
    }
    if (st.local_case_count) chips.append(badge(`本地案例 ${fmt(st.local_case_count, 0)} 个`));
    if (st.has_heavy_traffic) chips.append(badge("含重车交通数据"));
    if (st.has_asphalt_thickness) chips.append(badge("沥青面层厚度已关联"));
    if (st.has_service_age) chips.append(badge("服役年限已计算"));
    if ((st.conflict_count || 0) > 0) chips.append(badge(`字段冲突 ${fmt(st.conflict_count, 0)} 条`, "warn"));
    if ((st.ambiguous_count || 0) > 0) chips.append(badge(`边界待核 ${fmt(st.ambiguous_count, 0)} 条`, "warn"));
    box.append(head);
    if (chips.children.length) box.append(chips);
    root.append(box);
  }
  renderFieldCues(root, inventory ? inventoryMetrics : m);
  if (trace) {
    root.append(el("h3", "原格核验结果"));
    for (const row of trace.l2_preview) root.append(traceResult({ rows: [row] }));
    if (focus === trace.artifact_id) return;
  }
  function files() {
    root.append(el("h3", "源文件与工作表"));
    paged(root, inventory, api, (host, rows) => {
      const columns = [["file", "源文件"], ["sheet", "工作表"]];
      if (rows.some((r) => r.role)) columns.push([(r) => tableRoleLabel(r.role), "表格类型"]);
      if (rows.some((r) => r.rows != null)) columns.push(["rows", "记录数"]);
      host.append(table(rows, columns));
    });
  }
  if (sourceFirst) files();
  if (measured) {
    const groups = metrics(measured).group_by || [];
    if (groups.length) {
      root.append(el("h3", "实测分组统计"), el("p", "按指标和评分口径分别汇总，有效数包含实测零。", "muted"));
      paged(root, measured, api, (host, rows) => host.append(table(rows, groupedColumns(groups))),
        { sort: [["count", "有效数"], ["mean", "均值"], ["min", "最小值"], ["max", "最大值"]] });
    } else {
      root.append(el("h3", "实测明细"));
      paged(root, measured, api, (host, rows) => renderMeasuredRows(host, rows, measured.artifact_id, api),
        { sort: [["value", "指标"], ["year", "年份"]] });
    }
  }
  if (!sourceFirst && inventory) files();
  if (!inventory && !measured && !trace) root.append(notice("本轮尚无实测成果。"));
}

const relationLabels = {
  CONFLICTS_WITH: "冲突", EXCLUDES: "排除", REQUIRES: "要求", DEFINES: "定义", REFERENCES: "引用",
};
const chunkLabels = {
  table: "表格", paragraph: "段落", description: "用户说明", vision: "视觉摘要",
  ocr: "OCR 文字", image_metadata: "图片信息",
};

function renderEvidenceGraph(root, artifact, anchors) {
  const graph = metrics(artifact).evidence_subgraph;
  if (!graph || graph.packed_by !== "pcst") return;
  const box = el("section", null, "supplemental-summary evidence-graph");
  const head = el("div", null, "supplemental-summary-head");
  head.append(el("strong", "PCST 证据子图"),
    el("small", `${fmt(graph.node_count)} 个节点 · ${fmt(graph.edge_count)} 条关系 · 扩展 ${fmt(graph.expanded_count)} 条`));
  box.append(head);
  const endpoint = (id) => {
    const target = anchors.get(id);
    if (!target) return el("span", id || "关联条款", "source-line");
    const link = el("a", target.title);
    link.href = "#" + target.id;
    return link;
  };
  // Older receipts retained just the edge ID. Resolve only endpoints actually recorded in this artifact.
  for (const edge of graph.edges || []) {
    const rows = artifact.l2_preview || [];
    const from = edge.from_id || rows.find((r) => r.related_edges?.some((e) => e.edge_id === edge.edge_id))?.clause_id;
    const to = edge.to_id || rows.find((r) => r.via_edge === edge.edge_id)?.clause_id;
    const line = el("div", null, "evidence-edge");
    const relation = Object.hasOwn(relationLabels, edge.relation_type) ? relationLabels[edge.relation_type] : edge.relation_type;
    line.append(endpoint(from), el("span", `${relation} →`, "muted"), endpoint(to));
    if (edge.edge_id) line.title = edge.edge_id;
    box.append(line);
  }
  if (graph.edge_count > graph.edges?.length) box.append(el("small", `此处展示前 ${graph.edges.length} 条关系。`));
  root.append(box);
}

function renderDocument(box, row) {
  const tags = el("div", null, "supplemental-chips");
  tags.append(badge("项目资料 · 仅供核对"));
  if (row.related_methods?.length) tags.append(badge(`相关工法 · ${list(row.related_methods)}，适用条件另核`, "warn"));
  if (Object.hasOwn(chunkLabels, row.chunk_kind)) tags.append(badge(chunkLabels[row.chunk_kind]));
  if (row.vision_status === "ok") tags.append(badge("已摘要"));
  else if (row.vision_status && row.vision_status !== "not_requested") {
    tags.append(badge(row.vision_status === "endpoint_vision_disabled" ? "待开启 --vision" : "OCR 降级", "warn"));
  }
  box.append(tags, el("h3", row.filename || row.doc_id || "项目资料"));
  if (Array.isArray(row.section_path) && row.section_path.length) {
    box.append(el("p", row.section_path.map(unwrapUntrusted).join(" › "), "document-section"));
  }
  box.append(el("p", `资料可用年 ${row.available_year ?? "待核"}`, "muted"));
  box.append(el("p", row.local_locator || row.source_locator || row.locator, "source-line"));
  if (row.text) box.append(el("p", row.text, "clause-text"));
  if (row.parent_excerpt && row.parent_excerpt !== row.text) {
    box.append(details("查看上文与下文", el("p", row.parent_excerpt, "clause-text")));
  }
}

function renderNormative(root, snapshot) {
  const seen = new Set();
  const results = turnArtifacts(selectedTurn(snapshot))
    .filter((r) => ["normative_refs", "project_documents"].includes(r.artifact_kind))
    .filter((r) => !seen.has(r.artifact_id) && seen.add(r.artifact_id));
  root.append(heading("规范条款与项目资料", "逐条查看已核验的原文锚点、表注和关联条款。"));
  let count = 0;
  for (const artifact of focusedFirst(results, snapshot.focusArtifactId)) {
    const anchors = new Map();
    for (const [i, row] of (artifact.l2_preview || []).entries()) {
      if (row.clause_id) anchors.set(row.clause_id, {
        id: `evidence-${count + i + 1}`,
        title: [row.standard_code || row.standard, row.clause_number].map(unwrapUntrusted).join(" "),
      });
    }
    renderEvidenceGraph(root, artifact, anchors);
    for (const row of artifact.l2_preview || []) {
      count += 1;
      const box = el("article", null, "clause-card");
      if (artifact.artifact_kind === "project_documents") {
        renderDocument(box, row);
      } else {
        const target = anchors.get(row.clause_id);
        if (target) {
          box.id = target.id;
          box.tabIndex = -1;
        }
        box.append(el("h3", target?.title || row.standard_code || row.standard || row.clause_title || "规范条款"));
        if (row.subgraph_role === "expanded_edge") box.append(badge("PCST 关联条款"));
        box.append(badge(row.anchor_verified ? "原文已核验 · anchor_verified" : "原文锚点待核", row.anchor_verified ? "" : "warn"));
        if (row.retrieval_tier) {
          box.append(badge(evidenceRegions[row.retrieval_tier] || row.retrieval_tier,
            row.retrieval_tier === "approved_normative" ? "" : "warn"),
            badge(row.verbatim_verified === true ? "逐字匹配" : "逐字待核"));
        }
        if (row.clause_title) box.append(el("h4", row.clause_title));
        box.append(el("p", row.verbatim_text || row.text || row.excerpt || "无可展示原文", "clause-text"));
        if (row.source_locator) box.append(el("p", row.source_locator, "source-line"));
        (row.table_footnotes || []).forEach((note, i) => {
          const foot = el("aside", null, "footnote");
          foot.append(el("strong", `表注 ${i + 1}`), el("p", note));
          if (row.footnote_locators?.[i]) foot.append(el("small", row.footnote_locators[i]));
          box.append(foot);
        });
        for (const loc of (row.footnote_locators || []).slice(row.table_footnotes?.length || 0)) {
          box.append(el("p", loc, "source-line"));
        }
        if (row.matched_rules?.length) {
          const rules = row.matched_rules.map((r) => el("p",
            [r.rule_id || r.source_clause_id, r.treatment_id, r.summary || r.rule_type].filter(Boolean).join(" · ") || r));
          box.append(details(`匹配规则 ${rules.length} 条`, ...rules));
        }
        if (row.related_edges?.length) {
          box.append(details(`关联条款 ${row.related_edges.length} 条`,
            table(row.related_edges, [["relation_type", "关系"], ["to_id", "关联对象"]])));
        }
      }
      root.append(box);
    }
  }
  if (!count) root.append(notice("本轮没有匹配的条款或项目资料。"));
}

function renderCases(root, snapshot) {
  const artifact = findArtifact(snapshot, "historical_cases");
  const m = metrics(artifact);
  const pre = m.pre_pci_quantiles || {};
  root.append(heading("历史工程案例", "统计覆盖整个匹配队列。下方仅展示返回的代表案例。"));
  root.append(notice("非因果观测　养护前后的变化仅供描述，历史采用记录不能证明工法适用。"));
  if (!artifact) return root.append(notice("本轮未返回历史案例。"));
  root.append(kpis([
    ["队列样本", fmt(m.cohort_total)], ["走廊案例", fmt(m.parent_corridor_count)],
    ["单元子案例", fmt(m.unit_subcase_count)], ["前测 PCI 中位数", fmt(pre.p50),
      `P25 / P75　${fmt(pre.p25)} / ${fmt(pre.p75)}`],
    ["观测 ΔPCI 中位数", fmt(m.observed_pci_delta_quantiles?.p50)],
    ["右删失率", numeric(m.right_censored_ratio) ? `${fmt(m.right_censored_ratio * 100, 1)}%` : "待核"],
  ]));
  (artifact.l2_preview || []).forEach((row, i) => {
    const box = el("article", null, "case-card");
    box.append(el("h3", `代表案例 ${String(i + 1).padStart(2, "0")}`), badge(`质量等级 ${row.case_quality_grade || "待核"}`));
    if ((row.case_origin || m.case_source) === "project_local") {
      box.append(badge("项目本地案例"), el("p",
        `前测 ${row.before_eval_year ?? "待核"} 年 → 养护 ${row.reported_year ?? "待核"} 年 → 后测 ${row.after_eval_year ?? "待核"} 年`,
        "muted"));
    }
    box.append(el("p", `${unwrapUntrusted(row.treatment_id) || "工法待核"}　前测 PCI ${fmt(row.pre_pci_standard ?? row.pre_pci_band)}`));
    box.append(el("p", `养护后评价年份 ${row.after_eval_year ?? "待核"}　观测 ΔPCI ${fmt(row.observed_pci_delta)}`));
    if (row.summary_text) box.append(details("查看案例摘要", el("p", row.summary_text, "clause-text")));
    box.append(el("small", row.case_id, "muted"));
    root.append(box);
  });
  if (!artifact.l2_rows) root.append(notice("本次筛选未返回代表案例。"));
}

function levels(data) {
  const strip = el("div", null, "level-strip");
  for (const level of ["L1", "L2", "L3"]) {
    if (data[level]) strip.append(badge(`${level}　${status(data[level])}`, level === "L1" ? "" : "warn"));
  }
  return strip;
}

function location(row) {
  return [row.route || row.route_id, row.section, status(row.direction), row.lane && `${row.lane} 车道`]
    .filter(Boolean).map(unwrapUntrusted).join(" / ");
}

function renderScreening(root, snapshot, api) {
  const readiness = findArtifact(snapshot, "readiness");
  const screening = findArtifact(snapshot, "screening");
  root.append(heading("分层筛查与补测", "L1 网级初筛　L2 项目核验　L3 施工设计"));
  if (readiness) {
    const m = metrics(readiness);
    root.append(levels(m.levels || {}), kpis([
      ["路段", fmt(m.total_segments)], ["有基期路段", fmt(m.baseline_segments)], ["同址相邻年配对", fmt(m.adjacent_pairs)],
    ]));
    if (m.missing?.length) root.append(notice(`计价待补　${list(m.missing)}`));
    if (!screening || readiness.artifact_id === snapshot.focusArtifactId) {
      return paged(root, readiness, api, (host, rows) => host.append(table(rows, [
        [location, "位置"], ["segment_id", "路段"], ["adjacent_pairs", "配对数"],
        [(r) => r.baseline_available ? "可用" : status(r.reason), "基期"],
      ])));
    }
  }
  const artifact = screening;
  if (!artifact) return root.append(notice("本轮未产生工法筛查明细。"));
  const m = metrics(artifact);
  const triage = m.triage || {};
  root.append(kpis([
    ["候选路段", fmt(m.candidate_count)], ["预防养护候选", fmt(triage.preventive_candidate)],
    ["修复复核队列", fmt(triage.rehab_review_queue)], ["常规监测", fmt(triage.routine_monitoring)],
    ["低 PCI 复查", fmt(triage.fallback_low_pci_inspection_queue)], ["基期待核", fmt(triage.verify_baseline)],
    ["补测预算", money(m.voi_budget_yuan)], ["已分配", money(m.spent_yuan)], ["VoI 目标值", fmt(m.voi_objective, 4)],
  ]));
  if (artifact.selected_packages?.length) {
    const packages = artifact.selected_packages;
    root.append(details(`入选补测包 ${packages.length} / ${artifact.selected_package_count}`, table(packages, [
      ["segment_id", "路段"], ["package_id", "补测包"], [(r) => money(r.unit_cost_yuan), "单次费用"],
      [(r) => r.first_on_route ? money(r.mobilisation_cost_yuan) : "—", "首次进场费"],
      [(r) => list(r.fields), "核验字段"],
    ])));
  }
  root.append(el("h3", "路段与工法"));
  paged(root, artifact, api, (host, rows) => {
    const ranking = [];
    rows.forEach((row, i) => {
      const group = details(`${location(row) || row.segment_id} · ${status(row.L1) || "待核"}`);
      group.open = i === 0;
      group.append(el("p", row.segment_id, "source-line"), levels(row));
      group.append(el("p", `候选状态　${status(row.candidate_state) ?? "待核"}`, "muted"));
      renderFieldCues(group, row);
      if (row.missing_indicators?.length) group.append(notice(`缺项　${list(row.missing_indicators)}`));
      if (row.conflicting_indicators?.length) group.append(notice(`冲突　${list(row.conflicting_indicators)}`));
      if (row.treatments?.length) {
        group.append(table(row.treatments, [
          ["treatment_id", "工法"], ["region", "适用性"],
          [(t) => `[${fmt(t.Bel, 3)}, ${fmt(t.Pl, 3)}]`, "[Bel, Pl]"],
          [(t) => list(t.min_verification_set), "L2 必核项"],
        ]));
      }
      for (const pack of row.selected_packages || []) {
        group.append(badge(`入选　${pack.package_id}　${money(pack.unit_cost_yuan)}`));
      }
      (row.voi_ranking || []).forEach((item, index) => {
        ranking.push({ segment: row.segment_id, rank: index + 1, ...item });
      });
      host.append(group);
    });
    if (ranking.length) {
      host.append(el("h3", "本页逐段补测优先级"), table(ranking, [
        ["segment", "路段"], ["rank", "段内顺序"], ["package", "补测包"], [(r) => fmt(r.objective, 4), "VoI 目标值"],
      ]));
    }
  });
}

const DEFAULT_FORECAST_METRIC = "PCI";

// One entry per segment and year. Missing scores are never coerced to zero.
function forecastPoints(raw, key) {
  const points = new Map();
  for (const p of Array.isArray(raw) ? raw : []) {
    if (Number.isInteger(p?.year) && numeric(p[key])) points.set(p.year, p);
  }
  return [...points.values()].sort((a, b) => a.year - b.year);
}

function annualForecastStats(points, key) {
  const years = new Map();
  for (const p of points) {
    if (!years.has(p.year)) years.set(p.year, { sum: 0, n: 0, lower: Infinity, upper: -Infinity });
    const group = years.get(p.year);
    group.n += 1;
    group.sum += p[key];
    const lower = p[`${key}_min`], upper = p[`${key}_max`];
    if (numeric(lower) && numeric(upper) && lower <= upper) {
      group.lower = Math.min(group.lower, lower);
      group.upper = Math.max(group.upper, upper);
    }
  }
  const mean = [];
  const bounds = [];
  for (const year of [...years.keys()].sort((a, b) => a - b)) {
    const { sum, n, lower, upper } = years.get(year);
    mean.push({ year, [key]: sum / n, n });
    if (numeric(lower)) bounds.push({ year, lower, upper });
  }
  return { mean, bounds };
}

function summarizeForecast(individual, key, originYear) {
  const { mean, bounds } = annualForecastStats(individual.flatMap((s) => s.points), key);
  const historicalMean = annualForecastStats(individual.flatMap((s) => s.historical), key).mean;
  return { individual, mean, bounds, historicalMean, originYear };
}

export function forecastSeries(rows, metric = DEFAULT_FORECAST_METRIC, asOfYear = null) {
  const key = metric.toLowerCase();
  const eligible = rows.map((row) => ({ row, points: forecastPoints(row.yearly, key) }))
    .filter(({ points }) => points.length);
  const firstYear = Math.min(...eligible.map(({ points }) => points[0].year));
  const rowOrigin = eligible.find(({ row }) => Number.isInteger(row.as_of_year))?.row.as_of_year;
  const originYear = Number.isInteger(asOfYear) ? asOfYear : rowOrigin ?? (eligible.length ? firstYear - 1 : null);
  const individual = eligible.map(({ row, points }, i) => {
    const origin = row.as_of_year ?? asOfYear;
    const cutoff = Number.isInteger(origin) ? Math.min(origin, originYear) : originYear;
    // An explicit empty history is authoritative. Only older artifacts need a baseline fallback.
    const raw = row.historical ?? [{ year: origin, [key]: row[`baseline_${key}`] }];
    const historical = forecastPoints(raw, key).filter((p) => p.year < firstYear && p.year <= cutoff);
    const interval = numeric(row.start_m) && numeric(row.end_m) ? `${row.start_m}–${row.end_m} m` : "";
    const label = [location(row), interval, unwrapUntrusted(row.segment_id)].filter(Boolean).join(" · ") || `路段 ${i + 1}`;
    return { segment: row.segment_id, label, points, historical };
  });
  return summarizeForecast(individual, key, originYear);
}

function contiguous(points) {
  const groups = [];
  for (const point of points) {
    if (groups.at(-1)?.at(-1)?.year !== point.year - 1) groups.push([]);
    groups.at(-1).push(point);
  }
  return groups;
}

function svgNode(name, attrs, text) {
  const item = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attrs)) item.setAttribute(key, value);
  if (text != null) item.textContent = text;
  return item;
}

// Each run contains consecutive years. Limit the tangents so the curve stays
// between measured endpoints and never invents a peak in a missing year.
function forecastCurve(points, x, y, key) {
  const coords = points.map((p) => [x(p.year), y(p[key])]);
  const pair = (a, b) => `${a.toFixed(2)} ${b.toFixed(2)}`;
  if (coords.length === 2) return `M${pair(...coords[0])} L${pair(...coords[1])}`;
  const slopes = coords.slice(1).map((p, i) => p[1] - coords[i][1]);
  const tangent = (i) => {
    const a = slopes[i - 1] ?? slopes[i], b = slopes[i] ?? slopes[i - 1];
    return a * b > 0 ? 2 * a * b / (a + b) : 0;
  };
  return coords.map(([cx, cy], i) => {
    if (!i) return `M${pair(cx, cy)}`;
    const [px, py] = coords[i - 1];
    const dx = (cx - px) / 3;
    return `C${pair(px + dx, py + tangent(i - 1) / 3)} ${pair(cx - dx, cy - tangent(i) / 3)} ${pair(cx, cy)}`;
  }).join(" ");
}

function chartScale(scores, top, bottom) {
  const min = Math.min(...scores), max = Math.max(...scores);
  const step = [2.5, 5, 10, 20].find((s) => max - min <= s * 5) ?? Math.ceil((max - min) / 5);
  const ceiling = Math.ceil((max < 99 ? max + 1 : max) / step) * step;
  const floor = Math.floor((min > 1 ? min - 1 : min) / step) * step;
  const low = Math.min(floor, Math.max(0, ceiling - 4 * step));
  const high = Math.max(ceiling, low + 4 * step);
  return { low, high, step, y: (value) => bottom - (bottom - top) * (value - low) / (high - low) };
}

function forecastSvg({ individual, mean, bounds, historicalMean, originYear }, metric, samples, segmentLabel, habit) {
  const key = metric.toLowerCase();
  const hasHistory = historicalMean.length > 0;
  const scope = segmentLabel || `本页 ${individual.length} 个可预测路段`;
  const svg = svgNode("svg", {
    viewBox: "0 0 580 258", class: "svg-chart", role: "img",
    "aria-label": `${scope} · ${metric} ${hasHistory ? "历史实测与" : ""}模型预测${bounds.length ? "及上下界" : ""}`,
  });
  const all = [...historicalMean, ...mean];
  const start = all[0].year, end = mean.at(-1).year;
  const scores = [...all, ...samples.flatMap((r) => [...r.historical, ...r.points])].map((p) => p[key]);
  scores.push(...bounds.flatMap((b) => [b.lower, b.upper]));
  if (numeric(habit)) scores.push(habit);
  const left = 52, right = 560, top = 49, bottom = 222;
  const { low, high, step, y } = chartScale(scores, top, bottom);
  // Leave room for a measured zone even when the only observation is the baseline.
  const firstX = left + (hasHistory && start === originYear ? 132 : 20);
  const lastX = right - (end - start > 8 ? 52 : 20);
  const x = (year) => start === end ? (left + right) / 2 : firstX + (lastX - firstX) * (year - start) / (end - start);
  const divider = hasHistory ? x(Math.min(originYear, mean[0].year - 1)) : left;
  function zone(x1, x2, fill, label, anchor, name) {
    svg.append(svgNode("rect", { x: x1, y: 8, width: x2 - x1, height: bottom - 8, fill }));
    svg.append(svgNode("text", { x: anchor === "start" ? x1 + 10 : x2 - 10, y: 29,
      class: name, "text-anchor": anchor }, label));
  }
  if (hasHistory) zone(left, divider, "#edf4fc", "历史实测", "start", "chart-history");
  zone(divider, right, "#fff5eb", "新增预测", "end", "chart-forecast");
  svg.append(svgNode("text", { x: left - 9, y: 29, "text-anchor": "end", class: "chart-axis-title" }, metric));
  for (let tick = low; tick <= high; tick += step) {
    const grid = { x1: left, x2: right, y1: y(tick), y2: y(tick), stroke: tick === low ? "#b5c2cd" : "#d5dfe6" };
    if (tick !== low) grid["stroke-dasharray"] = "3 4";
    svg.append(svgNode("line", grid), svgNode("text", {
      x: left - 9, y: y(tick) + 4, "text-anchor": "end",
    }, fmt(tick)));
  }
  if (hasHistory) {
    const labelX = Math.min(right - 128, Math.max(left + 128, divider));
    svg.append(svgNode("line", { x1: divider, x2: divider, y1: 35, y2: bottom, stroke: "#64748b",
      "stroke-width": 1.5, "stroke-dasharray": "4 4", class: "forecast-origin" }),
      svgNode("text", { x: labelX, y: 29, "text-anchor": "middle", class: "chart-origin" }, `起报年 ${originYear}`));
  }
  let lastTick = -Infinity;
  for (const { year } of all) {
    const cx = x(year);
    svg.append(svgNode("line", { x1: cx, x2: cx, y1: bottom, y2: bottom + 5, stroke: "#adbbc6" }));
    if (year !== end && (cx - lastTick < 42 || x(end) - cx < 42)) continue;
    svg.append(svgNode("text", { x: cx, y: bottom + 22, "text-anchor": "middle" }, year));
    lastTick = cx;
  }
  const rangeTitle = (p) => `${p.year} 年　${metric} ${fmt(p.lower)}–${fmt(p.upper)}`;
  for (const group of contiguous(bounds)) {
    if (group.length === 1) {
      const p = group[0], cx = x(p.year);
      const bar = svgNode("g", { stroke: "#b4690c", "stroke-width": 2, class: "forecast-range" });
      bar.append(svgNode("title", {}, `模型预测上下界　${rangeTitle(p)}`),
        svgNode("line", { x1: cx, x2: cx, y1: y(p.lower), y2: y(p.upper) }));
      for (const edge of [p.lower, p.upper]) {
        bar.append(svgNode("line", { x1: cx - 7, x2: cx + 7, y1: y(edge), y2: y(edge), class: "forecast-range-cap" }));
      }
      svg.append(bar);
    } else {
      const edge = (points, field) => points.map((p) => `${x(p.year)} ${y(p[field])}`).join(" L");
      const d = `M${edge(group, "upper")} L${edge([...group].reverse(), "lower")} Z`;
      const band = svgNode("path", { d, fill: "#fed7aa", "fill-opacity": .66, class: "forecast-envelope" });
      band.append(svgNode("title", {}, `模型预测上下界　${group.map(rangeTitle).join("，")}`));
      svg.append(band);
    }
  }
  function plot(history, predictions, label, primary) {
    const blue = primary ? "#1d5fa7" : "#83a8c9", orange = primary ? "#d95f02" : "#d79a74";
    const width = primary ? 3 : 1.4;
    function line(points, predicted, title, bridge = false) {
      if (points.length < 2) return;
      const path = svgNode("path", {
        d: forecastCurve(points, x, y, key), fill: "none", stroke: predicted ? orange : blue,
        "stroke-width": width, "stroke-linecap": predicted ? "butt" : "round", "stroke-linejoin": "round",
        ...(predicted ? { "stroke-dasharray": "7 4" } : {}),
        ...(bridge ? { class: "forecast-bridge" } : {}),
      });
      path.append(svgNode("title", {}, title));
      svg.append(path);
    }
    const prefix = label ? `${label}　` : "";
    const last = history.at(-1);
    if (last && last.year === originYear && predictions[0].year === last.year + 1) {
      line([last, predictions[0]], true, `${prefix}历史实测至模型预测`, true);
    }
    for (const [points, predicted] of [[history, false], [predictions, true]]) {
      const color = predicted ? orange : blue;
      const title = `${prefix}${predicted ? "模型预测" : "历史实测"}${label ? "" : "均值"}`;
      for (const group of contiguous(points)) line(group, predicted, title);
      for (const p of points) {
        const marker = svgNode("circle", {
          cx: x(p.year), cy: y(p[key]), r: primary ? 4.7 : 2.2,
          fill: predicted ? "#ffffff" : color, stroke: predicted ? color : "#ffffff",
          "stroke-width": primary ? 2.2 : 1.2,
        });
        marker.append(svgNode("title", {}, `${title}　${p.year} 年　${metric} ${fmt(p[key])}`));
        svg.append(marker);
      }
    }
  }
  for (const s of samples) plot(s.historical, s.points, s.label, false);
  plot(historicalMean, mean, segmentLabel, true);
  if (numeric(habit)) {
    const anchor = x(end), cy = y(habit);
    // With a wide project envelope the two means may be only a few pixels apart.
    const nearby = Math.abs(cy - y(mean.at(-1)[key])) < 14;
    const cx = nearby ? anchor + 15 : anchor;
    if (nearby) svg.append(svgNode("line", { class: "forecast-habit-guide",
      x1: anchor + 5, x2: cx, y1: cy, y2: cy, stroke: "#75628f", "stroke-width": 1.5 }));
    const ref = svgNode("path", { d: `M${cx} ${cy - 6} l6 6 -6 6 -6 -6 Z`,
      class: "forecast-habit", fill: "#fff", stroke: "#75628f", "stroke-width": 2 });
    ref.append(svgNode("title", {}, `往年习惯参考　${end} 年　${metric} ${fmt(habit)}`));
    svg.append(ref);
  }
  return svg;
}

function cohortSeries(cohort, key, originYear) {
  const yearly = forecastPoints(cohort?.yearly, "mean").filter((p) => p.n > 0);
  if (!yearly.length || !(cohort.n > 0)) return null;
  const origin = originYear ?? yearly[0].year - 1;
  const point = (p) => ({ year: p.year, [key]: p.mean, n: p.n });
  const historicalMean = forecastPoints(cohort.historical, "mean")
    .filter((p) => p.year <= origin && p.n > 0).map(point);
  if (numeric(cohort.baseline_mean) && historicalMean.at(-1)?.year !== origin) {
    historicalMean.push({ year: origin, [key]: cohort.baseline_mean, n: cohort.n });
  }
  const bounds = yearly.filter((p) => numeric(p.min) && numeric(p.max) && p.min <= p.max)
    .map((p) => ({ year: p.year, lower: p.min, upper: p.max }));
  return { individual: [], mean: yearly.map(point), bounds, historicalMean, originYear: origin };
}

export function buildForecastChart(series, metric, m = {}) {
  const { individual, originYear } = series;
  const key = metric.toLowerCase();
  const cohort = cohortSeries(m.cohort_summary, key, originYear);
  const projectLabel = cohort ? `${m.scope_label || "全项目"}均值（共 ${fmt(m.cohort_summary.n, 0)} 段）` : "";
  const figure = el("figure", null, "forecast-figure");
  const caption = el("figcaption", null, "chart-key");
  const header = el("div", null, "forecast-heading");
  const selector = el("select", null, "forecast-scope");
  selector.setAttribute("aria-label", "图表范围");
  const sampleCount = Math.min(4, individual.length);
  if (cohort) selector.append(new Option(projectLabel, "cohort"));
  if (sampleCount) selector.append(new Option(`本页均值 + 前 ${sampleCount} 段`, "samples"), new Option("仅看本页均值", "mean"));
  individual.forEach((s, i) => selector.append(new Option(`${i + 1}. ${s.label}`, String(i))));
  selector.value = cohort ? "cohort" : "samples";
  header.append(el("strong", `${metric} 年度对比`), selector);
  const summary = el("div", null, "forecast-summary");
  summary.setAttribute("aria-live", "polite");
  const legend = el("div", null, "chart-legend");
  caption.append(header, summary, legend);
  const content = el("div", null, "forecast-content");
  figure.append(caption, content);

  const span = (points) => points.length === 1 ? String(points[0].year) : `${points[0].year}–${points.at(-1).year}`;
  function redraw() {
    const selected = individual[selector.value];
    const project = selector.value === "cohort";
    const view = project ? cohort : selected ? summarizeForecast([selected], key, originYear) : series;
    const { mean, historicalMean, bounds } = view;
    const habit = project && mean.length === 1 && mean[0].year === view.originYear + 1
      ? m.jump_diagnostics?.observed_habit_mean : null;
    const samples = selector.value === "samples" ? individual.slice(0, sampleCount) : [];
    const scope = project ? projectLabel : selected?.label;
    selector.title = scope || `本页 ${individual.length} 个可预测路段`;
    const baseline = historicalMean.find((p) => p.year === view.originYear)?.[key];
    function change(point) {
      if (!numeric(baseline)) return "—";
      if (point.year === view.originYear) return "基期";
      const delta = Number((point[key] - baseline).toFixed(3));
      const tone = delta > 0 ? "positive" : delta < 0 ? "negative" : "neutral";
      return el("span", `${delta > 0 ? "+" : ""}${fmt(delta, 3)}`, `forecast-delta ${tone}`);
    }

    summary.replaceChildren();
    legend.replaceChildren();
    if (historicalMean.length) {
      summary.append(el("span", `实测 ${span(historicalMean)}`, "chart-history"));
      legend.append(el("span", selected ? "历史实测" : "历史实测均值", "legend-item legend-history"));
    }
    summary.append(el("span", `预测 ${span(mean)}`, "chart-forecast"));
    if (numeric(baseline)) {
      const delta = el("span", "末年较基期 ", "forecast-difference");
      delta.append(change(mean.at(-1)));
      summary.append(delta);
    }
    const forecastName = m.jump_diagnostics?.natural_decay_primary ? "无养护自然衰减" : "模型预测";
    legend.append(el("span", selected ? forecastName : forecastName + "均值", "legend-item legend-forecast"));
    if (numeric(habit)) legend.append(el("span", `往年习惯参考 ${fmt(habit)}`, "legend-item legend-habit"));
    if (samples.length) legend.append(el("span", `前 ${sampleCount} 段`, "legend-item legend-sample"));
    if (bounds.length) {
      const range = el("span", project ? "各段预测区间包络" : "预测上下界", "legend-item legend-band");
      if (project) range.title = "按年取各段预测区间的最低下界和最高上界，反映路段间的差异。";
      legend.append(range);
    }

    const annual = [...historicalMean, ...mean];
    content.replaceChildren(forecastSvg(view, metric, samples, scope, habit), table(annual, [
      ["year", "年份"], [(p) => p.year < mean[0].year ? badge("历史实测", "chart-history")
        : badge("模型预测", "chart-forecast"), "数据来源"],
      ["n", "有效段数"], [(p) => fmt(p[key], 3), `平均 ${metric}`], [change, "较基期变化"],
    ], "forecast-annual"));
  }
  selector.addEventListener("change", redraw);
  redraw();
  return figure;
}

function signedScore(value) {
  if (!numeric(value)) return "—";
  const rounded = Number(value.toFixed(2));
  return `${rounded > 0 ? "+" : ""}${fmt(rounded)}`;
}

function jumpDiagnostics(m) {
  const d = m.jump_diagnostics;
  const card = el("section", null, "jump-diagnostics");
  card.append(el("h3", "无养护自然衰减与历史回升诊断"));
  const longTerm = numeric(d.censored_pairs);
  const source = m.data_maturity_tier === "L1_cold_start" ? "迁移来源路网" : "本地历史";
  card.append(el("p", `${source} ${fmt(d.n_pairs, 0)} 对 · 评分回升 ≥ ${fmt(d.jump_threshold)} 分计为候选`, "muted"));
  const list = el("dl");
  function line(label, items) {
    list.append(el("dt", label), el("dd", items.filter(Boolean).join(" · ")));
  }
  line("IPCW 纠偏", [
    longTerm ? `剔除 ${fmt(d.censored_pairs, 0)} 对，保留 ${percent(d.non_jump_retention_rate)}`
      : `非回升样本保留 ${percent(d.untreated_retention_rate)}`,
    `有效样本量 ${fmt(d.ipcw_ess, 1)}`, `最大权重 ${fmt(d.ipcw_max_weight)}`,
    numeric(d.ipcw_loss_shift) && `加权后平均损失变化 ${signedScore(d.ipcw_loss_shift)} 分`,
    `单调性违反 ${fmt(m.monotonic_violations ?? d.monotonic_violations, 0)} 次`,
  ]);
  line("隐性养护候选", [`历史回升 ${percent(d.historical_jump_rate)}`, `候选占比 ${percent(d.implicit_recovery_rate)}`,
    numeric(d.implicit_recovery_mean_gain) && `候选平均回升 ${fmt(d.implicit_recovery_mean_gain)} 分`,
    numeric(d.predicted_jump_propensity_mean) && `预测回升概率 ${percent(d.predicted_jump_propensity_mean)}`]);
  if (numeric(d.observed_habit_mean)) {
    line("首年均值对照", [`往年习惯 ${fmt(d.observed_habit_mean)}`, `无养护 ${fmt(d.natural_decay_mean)}`,
      `无养护较往年习惯 ${signedScore(d.habit_natural_gap)} 分`]);
  }
  line("测量噪声估计", [`小幅回升 ${percent(d.small_positive_noise_rate)}`,
    `半正态标准差 ${fmt(d.measurement_noise_std, 3)} 分`]);
  card.append(list, el("p", "历史评分回升仅作逆概率纠偏与隐性养护候选诊断，不等同于已确认施工记录或因果养护净效应。", "muted"));
  return card;
}

function forecastControls(controls, apply, order, m) {
  const route = el("select");
  route.setAttribute("aria-label", "筛选预测路线与管养分段");
  route.append(new Option("全部预测路线", ""));
  const mapping = m.route_mapping || [];
  mapping.forEach((r, i) => route.append(new Option(routeLabel(r), String(i))));
  const year = el("select");
  year.setAttribute("aria-label", "风险预测年");
  for (let h = 1; h <= m.horizon_years; h++) {
    const y = m.as_of_year + h;
    year.append(new Option(`${y} 年`, String(y)));
  }
  const risk = el("select");
  risk.setAttribute("aria-label", "按年筛选新增风险");
  risk.append(new Option("全部变化", ""), new Option("本年新跌破 80 分", "drop80"), new Option("本年新跌破 90 分", "drop90"));
  order.append(new Option("按预测年降幅排序（从大到小）", "annual_decline"));
  for (const select of [route, year, risk]) {
    if (select === route && !mapping.length) continue;
    select.addEventListener("change", apply);
    controls.append(select);
  }
  return (params) => {
    const selected = mapping[route.value];
    if (selected) {
      params.route_id = selected.route;
      if (selected.route_name) params.route_name = selected.route_name;
    }
    if (year.value) params.forecast_year = year.value;
    if (risk.value) params.risk = risk.value;
    if (order.value === "annual_decline") {
      delete params.sort_by;
      delete params.descending;
      params.sort_decline = true;
    }
  };
}

function routeLabel(row) {
  const code = row.route_code || row.route || row.route_id;
  return [...new Set([code, row.route_name || row.section].filter(Boolean))].join(" · ") || "路线待核";
}

function measuredSummary(root, m) {
  if (m.route_mapping?.length) {
    root.append(el("h3", `${m.route_code_count} 个路线编码 · ${m.management_section_count} 个管养分段`),
      table(m.route_mapping, [["route_code", "路线编码"], ["route_name", "管养分段"], [(r) => list(r.years), "检测年份"]]));
  }
  const rows = m.route_summary || [];
  if (!rows.length) return;
  const score = rows[0].metric;
  if (numeric(m.evaluated_m)) {
    root.append(kpis([[`${score} 里程加权均值`, fmt(m.weighted_mean, 4)], ["有效车道公里", fmt(m.evaluated_m/1000, 3)],
      ["有效评定单元", fmt(m.evaluated_units), `共 ${fmt(m.assessed_units)} 个单元`]]));
  }
  root.append(el("h3", "分路线全表统计"),
    el("p", "同一年份、指标与评分口径分别按有效长度加权。低于阈值的单元数按原始分值统计。", "muted"),
    table(rows, [[routeLabel, "路线与管养分段"], ["year", "年份"], ["metric", "指标"],
      ...(!rows.some(r=>r.score_version) ? [] : [["score_version", "评分口径"]]),
      ["evaluated_units", "有效单元"], [(r) => fmt(r.evaluated_m/1000, 3), "车道公里"],
      [(r) => fmt(r.weighted_mean, 4), "加权均值"],
      ...(score === "PQI" ? [[r => templateRate(r.good_rate_pct), "优良率 ≥80"],
        [r => templateRate(r.excellent_rate_pct), "优等率 ≥90"]] : []), ["below_80_units", "低于 80"], ["below_90_units", "低于 90"],
      [(r) => fmt(r.worst?.value), "最低分"],
      [(r) => r.worst ? `${fmt(r.worst.start_m)}–${fmt(r.worst.end_m)}` : "—", "最低分位置（米）"],
      [(r) => [status(r.worst?.direction),r.worst?.lane].filter(Boolean).join(" / "), "方向与车道"]]));
}

function annualChange(row, year, origin, key) {
  const point = (y) => y === origin ? row[`baseline_${key}`] : row.yearly?.find(p => p.year === y)?.[key];
  const a = point(year - 1), b = point(year);
  return numeric(a) && numeric(b) && !row.reason ? fmt(a-b, 3) : "—";
}

function forecastReview(row) {
  const bounds = (row.pqi_bounds || []).map(p => `${p.year} 年 ${range(p.lower, p.upper)}`);
  return [row.support_note, bounds.length ? `分项不全，PQI 可取范围 ${bounds.join("，")}` : ""].filter(Boolean).join(" ") || "—";
}


function forecastTrace(m) {
  const mode = {prequential_cross_year: "逐年向前校准", donor_loro_cross_year: "跨路线留一校准",
    spatial_single_cycle: "单周期空间分块"}[m.forecast_calibration_mode];
  const parts = ["v3.6", m.forecast_route, m.forecast_model, "首年 " + m.forecast_first_year_model,
    m.forecast_tail_model && "后续 " + m.forecast_tail_model, mode, m.forecast_validation_status];
  const box = el("section", null, "forecast-trace");
  box.append(el("p", parts.filter(Boolean).join(" · ")));
  if (m.forecast_warning_flags?.includes("non_stationary_jump_warning"))
    box.append(notice(m.forecast_comparison ? "历史跳变较多，请同时核对 B4-H 和基期持平预测。" : "历史跳变较多，请复核基期实测和养护记录。"));
  if (m.forecast_warning_flags?.length) box.append(el("small", m.forecast_warning_flags.join(" · ")));
  if (m.forecast_input_digest) box.append(details("预测输入摘要", el("code", m.forecast_input_digest)));
  return box;
}

function interval80(point, track) {
  const lo = point?.["pqi_q10_" + track], hi = point?.["pqi_q90_" + track];
  return numeric(lo) && numeric(hi) ? fmt(lo, 3) + " – " + fmt(hi, 3) : "—";
}

function renderForecast(root, snapshot, api) {
  const artifact = findArtifact(snapshot, "forecast");
  const m = metrics(artifact);
  const unified = m.forecast_release_version === "v3_6";
  const metric = m.metric || artifact?.artifact?.scope_summary?.metric || DEFAULT_FORECAST_METRIC;
  const reasonLabel = (reason) => reason === "missing_baseline" ? `缺少基期 ${metric}` : status(reason);
  const key = metric.toLowerCase();
  const baseline = `baseline_${key}`;
  const title = m.horizon_years ? `${m.horizon_years} 年 ${metric} 预测` : `${metric} 预测`;
  root.append(heading(title, m.availability || "模型预测按起报年截断历史特征。"));
  if (!artifact) return root.append(notice("本轮没有预测成果。"));
  const summary = el("div", null, "forecast-view-summary");
  root.append(summary);
  function summarize(root, m) {
    const cohort = m.cohort_summary;
    const last = cohortSeries(cohort, key, m.as_of_year)?.mean.at(-1);
    const primary = m.jump_diagnostics?.natural_decay_primary;
    const delta = last && numeric(cohort.baseline_mean) ? `较基期 ${signedScore(last[key] - cohort.baseline_mean)} 分` : "";
    root.append(kpis([
      ["可预测路段", fmt(m.forecastable_segments), `共 ${fmt(m.total_segments)} 段`],
      ...(last ? [[`${m.scope_label || "全项目"}基期均值`, fmt(cohort.baseline_mean), `${m.as_of_year} 年 · ${metric}`],
        [primary ? "末年无养护均值" : "末年预测均值", fmt(last[key]), `${last.year} 年 ${delta}`]]
        : [["预测值", fmt(m.valid_values)], ["缺少基期", fmt(m.missing_baseline_segments)]]),
    ]));
    const metaRow = el("div", null, "forecast-meta-row");
    metaRow.append(el("p", `起报年 ${m.as_of_year ?? "待核"}　模型 ${unified ? m.forecast_model : trackNames[m.decay_model || m.model] || "自动匹配标准引擎"}`, "muted"));
    if (last) metaRow.append(el("p", `预测值 ${fmt(m.valid_values)} 个　缺少基期 ${fmt(m.missing_baseline_segments)} 段`, "muted"));
    if (m.traffic_scenarios === true) {
      metaRow.append(badge("含重车交通情景", "forecast-traffic-badge"));
    }
    root.append(metaRow);
    const bySection = m.section_forecasts || [];
    if (bySection.length > 1) {
      const columns = Array.from({length:m.horizon_years}, (_,i)=>[r=>fmt(r.means[i],3), String(m.as_of_year+i+1)]);
      root.append(details(`分线逐年 ${metric} 均值 · ${bySection.length} 个管养分段`,
        el("p", m.aggregation_basis === "length_m" ?
          "每年均使用同一组可预测单元和实际长度。各分段均值按有效车道公里加权可还原总体预测均值。" :
          "当前范围存在缺失长度，分段和总体均按单元等权计算。", "muted"),
        table(bySection, [[routeLabel,"路线与管养分段"], [r=>`${fmt(r.count)} / ${fmt(r.total)}`,"可预测 / 总单元"],
          [r=>numeric(r.evaluated_m)?fmt(r.evaluated_m/1000,3):"待核","有效车道公里"],
          [r=>fmt(r.baseline,3),`${m.as_of_year} 实测`], ...columns], "forecast-section-means")));
    }
    const endRange = m.score_ranges?.at(-1);
    if (endRange) root.append(el("p", `${m.aggregation_basis === "unit_count" ? "存在缺失长度，按单元等权" : "按有效里程加权"} · ${endRange.year} 年逐段预测值范围 ${fmt(endRange.low, 3)}–${fmt(endRange.high, 3)} 分`, "muted"));
    if (m.partial_pqi_count) root.append(notice(`有 ${fmt(m.partial_pqi_count)} 个单元仅有 PQI 可取范围，未代填确定分值。`));
    if (m.persistence_review_count) root.append(notice(`${fmt(m.persistence_review_count)} 个单元的持平结果需复核，原因见逐段明细。`));
    if (m.triad_comparison) {
      const comparisons = Object.values(m.triad_comparison);
      root.append(el("h3", "一年期三引擎对比"),
        el("p", m.scenario_treatment ? `处治情景 · ${m.scenario_treatment}，仅反映观测关联。` : "自然变化情景", "muted"),
        table(comparisons, [
          [r => (trackNames[r.selected_model] || "待核") + (r.selected_model === m.selected_model ? "（主模型）" : ""), "模型"],
          ["n_units", "同址单元"], [r => fmt(r.mean_q50, 3), "中位数均值"],
          [r => fmt(r.mean_width80, 3), "80% 区间平均宽度"],
          [r => numeric(r.mean_p_deg) ? percent(r.mean_p_deg) : "—", "PCI 下降风险均值"],
          [r => fmt(r.max_abs_diff_vs_primary, 3), "与主模型最大绝对差"],
        ], "forecast-triad"),
        el("p", "按可比单元等权统计。下降风险指自然情景下 PCI 下降超过 0.5 分的概率。", "muted"),
        badge(m.cache_hit ? "命中缓存" : "实时拟合"));
      if (m.pbi_carry_forward) root.append(notice("PBI 沿用基期实测值。"));
    }
    if (unified) {
      root.append(forecastTrace(m), el("p", "次年 PQI 观测 80% 区间用于复检，自然 80% 区间用于敏感性分析。缺少校准支持时留空。"));
      if (m.forecast_comparison) {
        const c = m.forecast_comparison;
        root.append(el("h3", "次年同址对照 · " + metric), table([c], [
          ["n", "可比单元"], [r=>fmt(r["B4-H"], 3), "B4-H"], [r=>fmt(r.B1_persistence, 3), "B1_persistence（基期持平）"]
        ]));
      }
    } else if (m.selected_model) {
      const universal = m.forecast_release_version === "v3_4";
      const localAnnual = primary && ["regional_three_state_v3_4", "regional_three_state_lite_v3_4"].includes(m.selected_model);
      const modelLabel = localAnnual ? "IPCW 无养护自然衰减" : trackNames[m.selected_model] || "自动匹配标准引擎";
      root.append(el("h3", `${m.forecast_release_version === "v3_5" ? "P3.5" : universal ? "P3.4" : "P3.3"} · ${modelLabel}`),
        el("p", m.selection_rationale, "muted"));
      if (universal) {
        const tags = el("div", null, "forecast-meta-row");
        for (const value of [m.data_maturity_tier, m.feature_tier, m.calibration_mode, m.ood_warning_level]) {
          if (!value) continue;
          const tag = badge(Object.hasOwn(forecastLabels, value) ? forecastLabels[value] : "需核对模型适用范围",
            value === m.ood_warning_level ? "warn" : "");
          tags.append(tag);
        }
        if (typeof m.cache_hit === "boolean" && m.data_maturity_tier !== "L0_seed_frozen") {
          tags.append(badge(m.cache_hit ? "命中缓存" : "实时拟合"));
        }
        root.append(tags);
        if (m.data_maturity_tier === "L3_multi_year_adaptive") {
          root.append(details("模型选择依据", el("p", "数据条件为 L3 多年自适应，使用项目历年检测配对估计自然变化。")));
        }
        const gap = m.year1_coupling_gap;
        if (numeric(gap?.mean_gap)) {
          const contrast = primary ? "多年曲线 − 首年自然衰减" : "自然衰减 − 年度观测";
          const parts = [`首年耦合差（${contrast}）${metric} ${fmt(gap.mean_gap, 3)} 分`];
          if (numeric(gap.mean_abs_gap)) parts.push(`平均绝对差 ${fmt(gap.mean_abs_gap, 3)} 分`);
          if (numeric(gap.n)) parts.push(`${fmt(gap.n, 0)} 个同址单元`);
          root.append(el("p", parts.join(" · "), "muted"));
        }
      }
      if (numeric(m.joint_any_exceed_prob)) {
        root.append(el("p", `Copula 联合超限概率均值 ${percent(m.joint_any_exceed_prob)} · ${fmt(m.joint_risk_segments)} 个有联合风险估计的路段`));
      }
    }
    const reasons = Object.entries(m.missing_reasons || artifact.missing_reasons || {});
    if (reasons.length) {
      root.append(details("未预测路段的原因", ...reasons.map(([reason, count]) =>
        el("p", `${reasonLabel(reason)}　${fmt(count)} 段`))));
    }
  }
  let current = m;
  function refresh(view) {
    current = view ? { ...m, ...view } : m;
    // Fitted diagnostics belong to the original population and cannot be projected onto a subset.
    if (view && view.filtered !== false) {
      current = { ...current, jump_diagnostics: m.jump_diagnostics?.natural_decay_primary ? {natural_decay_primary:true} : null,
        joint_any_exceed_prob:null, year1_coupling_gap:null };
    }
    summary.replaceChildren();
    summarize(summary, current);
  }
  root.append(el("p", "新增跌破按上年达到阈值、本年低于阈值统计。首年与实测基期比较，缺少上年分值时不计入。", "muted"));
  paged(root, artifact, api, (host, rows) => {
    const m = current, cohort = m.cohort_summary;
    const last = cohortSeries(cohort, key, m.as_of_year)?.mean.at(-1);
    const series = forecastSeries(rows, metric, m.as_of_year);
    if (series.mean.length || last) host.append(buildForecastChart(series, metric, m));
    else host.append(notice(`本页无有效的逐年 ${metric} 数值，无法绘制曲线。请查看明细中的未算原因。`));
    if (m.jump_diagnostics?.natural_decay_primary && !m.filtered && m.jump_diagnostics.n_pairs != null) host.append(jumpDiagnostics(m));
    const years = (last ? cohort.yearly : series.mean).map((p) => p.year);
    const year = m.forecast_year || m.as_of_year + 1;
    host.append(el("h3", `逐段年度 ${metric}`), table(rows, [
      [routeLabel, "路线与管养分段"], [(r) => status(r.direction), "方向"], ["lane", "车道"],
      [(r) => numeric(r.start_m) && numeric(r.end_m) ? `${fmt(r.start_m)}–${fmt(r.end_m)}` : r.segment_id, "桩号范围（米）"],
      [(r) => fmt(r[baseline]), `基期 ${metric}`],
      ...years.map((year) => [(r) => fmt(r.yearly?.find((p) => p.year === year)?.[key]), String(year)]),
      [(r) => annualChange(r, year, m.as_of_year, key), `${year} 年降幅（分）`],
      ...(numeric(m.joint_any_exceed_prob) ? [[(r) => percent(r.yearly?.[0]?.joint_any_exceed_prob), "联合超限概率"]] : []),
      ...(unified ? [[r => interval80(r.yearly?.[0], "obs"), "次年 PQI 观测 80%"],
        [r => interval80(r.yearly?.[0], "nat"), "次年 PQI 自然 80%"]] : []),
      ...(unified && m.forecast_comparison ? ["B4-H", "B1_persistence"].flatMap(name => [
        [r => fmt(r.yearly?.[0]?.comparison?.[name]?.[key + "_q50"], 3), name + " 次年 " + metric],
        ...(name === "B1_persistence" || m.forecast_first_year_model !== name ? ["obs", "nat"].map(track => [
          r => interval80(r.yearly?.[0]?.comparison?.[name], track),
          name + (track === "obs" ? " 复检" : " 自然") + " PQI 80%"]) : [])
      ]) : []),
      [(r) => reasonLabel(r.reason), "未算原因"], [forecastReview, "复核提示"],
    ]));
  }, { sort: [[baseline, `基期 ${metric}`]], forecast: m, refresh, pending: () => summary.replaceChildren() });
}

function focusedFirst(items, aid) {
  return [...items].sort((a, b) => Number(b.artifact_id === aid) - Number(a.artifact_id === aid));
}

function comparisonPlans(comparison, snapshot) {
  const related = new Set((comparison.l2_preview || []).flatMap(r => [r.baseline, r.alternative]));
  return turnArtifacts(selectedTurn(snapshot))
    .filter(r => related.has(r.artifact_id) && r.artifact_kind === "plan" && r.status !== "incomplete")
    .map(metrics).filter(m => m.decision_version === "v4_1");
}

export function budgetReviewRows(snapshot, review = {}, comparison = null) {
  // Never silently fall back to a different comparison, session or saved project.
  if (!comparison) {
    const choices = turnArtifacts(selectedTurn(snapshot)).filter(r => r.artifact_kind === "comparison");
    comparison = choices.length === 1 ? choices[0] : choices.find(r => r.artifact_id === snapshot?.focusArtifactId);
  }
  if (!comparison) return [];
  const plans = comparisonPlans(comparison, snapshot);
  const readings = review.readings || plans.map(m => ({ budget_yuan: m.total_budget_yuan }));
  if (readings.length < 2) return [];
  const rows = [];
  for (const { budget_yuan: budget, display } of readings) {
    const candidates = plans.filter(m => numeric(budget) && m.total_budget_yuan === budget &&
      (review.horizon == null || review.horizon === m.horizon_years));
    if (candidates.length !== 1) return [];
    const { yearly_panel: panel, horizon_years: horizon } = candidates[0];
    if (!panel?.length || panel.length !== horizon || review.years?.some(y => !panel.some(r => r.year === y))) return [];
    for (const entry of panel) {
      const { year, evaluated_m: metres, mean_pqi_exact: mean } = entry;
      const valid = numeric(metres) && metres > 0 && numeric(mean) && mean >= 0 && mean <= 100;
      let verdict = valid ? "按本年看板" : "缺可评数据";
      if (valid && display != null && horizon === 1) {
        const digits = display.split(".")[1]?.length || 0;
        verdict = Number(fmt(mean, digits)) === Number(display) ? "一致" : "与本轮不符";
      }
      rows.push({budget, year, metres, mean: valid ? mean : null, verdict, display: horizon === 1 ? display : null});
    }
  }
  return rows;
}

export function renderBudgetReview(host, snapshot, review = {}, comparison = null) {
  const rows = budgetReviewRows(snapshot, review, comparison);
  host.append(el("p", "年度平均 PQI = Σ（单元养后 PQI × 单元车道长度）÷ 当年可评总长度。" +
    "跨年的累计改善量（分·公里·年）不能直接除以单元数。"));
  if (!rows.length) {
    host.append(notice("当前选中的一轮没有唯一匹配的预算对比。请先点选产生这些档位的同一轮比较，再核对期限和预算。未重排或改写原方案。"));
    return;
  }
  const columns = [[r => money(r.budget), "总预算档位"], ["year", "年度"],
    [r => fmt(r.metres == null ? null : r.metres / 1000, 3), "可评车道公里"],
    [r => fmt(r.mean, 6), "里程加权平均 PQI"]];
  if (review.readings && rows.some(r => r.display != null)) columns.push(["display", "提问中的数值"], ["verdict", "按所引小数位核对"]);
  host.append(table(rows, columns, "budget-review-table"),
    el("p", "核账请用本轮年度看板的里程加权均值。不同版本和不同可评范围应分列。各档差值按未舍入结果计算。", "muted"));
  if (review.readings && rows.some(r => r.display == null)) {
    host.append(el("p", "方案跨年，已逐年列出。未指定对应年份的单值不作一致性判断。", "muted"));
  }
}

function renderComparison(root, comparison, snapshot) {
  const references = turnArtifacts(selectedTurn(snapshot));
  const names = {
    spend_yuan: "支出（元）", scheduled_sections: "安排区段数", effective_budget_yuan: "有效预算（元）",
    horizon_years: "年限", demand_count: "需求数", valid_values: "预测值数", candidate_count: "候选数",
    requested_budget_yuan: "申请预算（元）", selected_area_m2: "入选面积（m²）",
    budget_yuan: "预算上限（元）", total_budget_yuan: "总预算上限（元）", annual_budget_yuan: "年度上限（元）",
    annual_caps_yuan: "各年上限（元）", target_good_rate: "路率目标（%）", target_pqi: "平均 PQI 目标",
    scheduled_units: "拟安排单元", total_treated_km: "安排里程（车道公里）", area_m2: "面积（㎡）",
    unfunded_units: "未排需求单元", unfunded_km: "未排需求（车道公里）", safety_review_units: "安全复核单元",
    preventive_km: "预防性里程（车道公里）", rehab_km: "修复性里程（车道公里）",
    present_value_yuan: "折现现值（元）", setup_yuan: "进场费（元）", preventive_cost_yuan: "预防性支出（元）",
    rehab_cost_yuan: "修复性支出（元）", minimum_required_yuan: "最低达标资金（元）",
    forecastable_segments: "可预测单元", voi_budget_yuan: "补测预算（元）", spent_yuan: "补测支出（元）",
  };
  const plans = comparisonPlans(comparison, snapshot);
  if (plans.length > 1) {
    root.append(el("h3", "同范围试算对照"), table(plans, [
      [r=>money(r.total_budget_yuan), "总预算上限"], [r=>money(r.spend_yuan), "名义支出"],
      [r=>fmt(r.total_treated_km,3), "安排车道公里"], ["scheduled_units", "安排单元"],
      ["scheduled_sections", "施工段"], [r=>fmt(r.unfunded_km,3), "未排需求车道公里"],
      [r=>fmt(r.yearly_panel?.at(-1)?.mean_pqi_exact,6), "末年养后平均 PQI"],
      [r=>templateRate(r.yearly_panel?.at(-1)?.good_rate_pct), "末年优良路率 ≥80"],
      ["safety_review_units", "安全复核单元"],
      [r=>r.solver_status === "time_limit_incumbent" ? "限时可行解" : r.solver_status === "certified" ? "已核验" : "见方案", "求解状态"],
    ], "commission-comparison"));
    const onlyBudget = (comparison.l2_preview || []).every(row =>
      row.changed_constraints?.length === 1 && row.changed_constraints[0] === "budget_yuan");
    if (onlyBudget && plans.every(m => numeric(m.total_budget_yuan))) {
      const check = el("div");
      renderBudgetReview(check, snapshot, {}, comparison);
      root.append(details("按年度核对平均 PQI 与可评里程", check));
      const sorted = [...plans].sort((a, b) => a.total_budget_yuan - b.total_budget_yuan);
      const pairs = sorted.slice(1).map((high, i) => ({high, low: sorted[i]}));
      const delta = (a, b, digits = 2) => numeric(a) && numeric(b) ? fmt(a - b, digits) : "—";
      root.append(el("h4", "相邻档变化（高档减低档）"), table(pairs, [
        [r => money(r.low.total_budget_yuan) + " → " + money(r.high.total_budget_yuan), "总预算档位"],
        [r => delta(r.high.spend_yuan, r.low.spend_yuan), "名义支出变化（元）"],
        [r => delta(r.high.total_treated_km, r.low.total_treated_km, 3), "安排车道公里变化"],
        [r => delta(r.high.scheduled_sections, r.low.scheduled_sections), "施工段数变化"],
        [r => delta(r.high.yearly_panel?.at(-1)?.mean_pqi_exact, r.low.yearly_panel?.at(-1)?.mean_pqi_exact, 6),
         "末年平均 PQI 变化（分）"],
        [r => delta(r.high.unfunded_km, r.low.unfunded_km, 3), "未排需求变化（车道公里）"],
      ], "budget-increments"));
    }
  }
  for (const row of comparison.l2_preview || []) {
    const a = references.find((r) => r.artifact_id === row.baseline);
    const b = references.find((r) => r.artifact_id === row.alternative);
    root.append(el("h3", "情景比较与差分敏感度"));
    const header = el("div", null, "scenario-columns");
    for (const [title, id, item] of [["基准", row.baseline, a], ["对比", row.alternative, b]]) {
      const box = el("article", null, "result-card");
      const m = metrics(item);
      box.append(el("strong", title), el("p", id, "source-line"));
      if (m.effective_budget_yuan != null) box.append(el("p", `预算 ${money(m.effective_budget_yuan)}`));
      if (m.spend_yuan != null) box.append(el("p", `支出 ${money(m.spend_yuan)}`));
      if (m.scheduled_sections != null) box.append(el("p", `安排 ${fmt(m.scheduled_sections)} 段`));
      header.append(box);
    }
    root.append(header);
    if (row.note) root.append(notice(row.note));
    if (row.parameter && Object.hasOwn(names, row.parameter)) {
      root.append(el("p", `变化参数 ${names[row.parameter]}　差值 ${fmt(row.delta_parameter)}`, "muted"));
    }
    const changes = Object.entries(row.delta || {}).filter(([key]) => Object.hasOwn(names, key)).map(([key, delta]) => ({
      name: names[key], base: fmt(metrics(a)[key]), other: fmt(metrics(b)[key]),
      delta: fmt(delta, 5), sensitivity: fmt(row.sensitivity?.[key], 8),
    }));
    if (changes.length) root.append(table(changes, [
      ["name", "指标"], ["base", "基准"], ["other", "对比"], ["delta", "差值"], ["sensitivity", "差分敏感度"],
    ]));
  }
}

export function scenarioSummaries(artifact) {
  const summaries = new Map();
  for (const entry of metrics(artifact).scenarios || []) {
    if (entry.scenario) summaries.set(entry.scenario, entry);
  }
  const names = [...(artifact.scenario_names || []), ...(artifact.l2_preview || []).map((r) => r.scenario)];
  for (const name of names) {
    if (name && !summaries.has(name)) summaries.set(name, { scenario: name });
  }
  return [...summaries.values()];
}

function renderScenarioCards(root, scenarios) {
  const cards = el("div", null, "scenario-cards");
  for (const m of scenarios) {
    const box = el("article", null, "result-card");
    box.append(el("strong", status(m.scenario)), badge(m.plan_level || "等级待核"));
    if (m.status) box.append(badge(status(m.status), m.status === "complete" ? "" : "warn"));
    box.append(kpis([
      ["有效预算", money(m.effective_budget_yuan ?? m.budget_yuan)],
      ["计划支出", money(m.spend_yuan)], ["安排区段", fmt(m.scheduled_sections)],
      ["入选面积", area(m.selected_area_m2 ?? m.scheduled_area_m2)],
    ]));
    if (m.demand_count != null) box.append(el("p", `初筛需求 ${fmt(m.demand_count)} 项`));
    if (m.strategy && m.strategy !== m.scenario) box.append(notice(`实际采用策略为${status(m.strategy)}。`));
    if (m.memory_conflicts?.length) box.append(notice(`工程前提冲突　${list(m.memory_conflicts)}`));
    cards.append(box);
  }
  root.append(cards);
}

const decayNames = { markov: "马尔可夫", modified_s: "修正 S", exponential: "负指数", piecewise: "分段折线" };

function annualPlan(root, m) {
  if (!Array.isArray(m.years) || !m.years.length) return;
  const head = el("div", null, "section-head");
  head.append(el("h3", "分年度规划汇总"), badge(decayNames[m.decay_model] ?? m.decay_model ?? "模型待核"));
  const pair = (a, b) => `${fmt(a)} / ${fmt(b)}`;
  const rate = (v) => numeric(v) ? `${fmt(v)}%` : "—";
  const available = m.selected_available !== false;
  root.append(head, table(m.years, [
    ["year", "年份"], ["sections", "施工段"], [(y) => money(available ? y.spend_yuan : null), "拟安排支出"],
    [(y) => money(y.pv_yuan), "费用现值"], [(y) => fmt(y.carbon_t), "碳排放 (t)"],
    [(y) => pair(y.reserve, y.pending), "储备 / 待核"],
    [(y) => pair(y.open_reserve, y.open_pending), "累计未完储备 / 待核"],
  ], "annual-plan"));
  if (m.yearly_assessments?.length) {
    root.append(details("分年度目标达标评估", table(m.yearly_assessments, [
      ["year", "年份"], ["group", "分组 / 方向"], ["metric", "指标"],
      [(y) => rate(y.target_percent), "目标路率"], [(y) => rate(y.percent), available ? "实际路率（情景）" : "基线路率"],
      [(y) => fmt(y.target_mean), "目标均值"], [(y) => fmt(y.mean), available ? "实际均值（情景）" : "基线均值"],
    ], "annual-plan")));
  }
}

// One yearly column group for each actual plan year, including historical libraries.
const templateKm = (value) => fmt(value, 3);
const templateWan = (yuan, wan) => fmt(numeric(yuan) ? yuan / 10000 : wan, 4);
const templateRate = (value) => numeric(value) ? `${fmt(value)}%` : "—";
const templateBounds = (lo, hi) => numeric(lo) && numeric(hi) ? `${fmt(lo)} – ${fmt(hi)}` : "—";
const amountWan = value => `${fmt(value / 10000, 6)} 万元`;
const gradeLabels = { expressway: "高速公路", class_1: "一级公路", class_2: "二级公路",
  class_3: "三级公路", class_4: "四级公路", unknown: "等级待核" };
const gradeLabel = key => Object.hasOwn(gradeLabels, key) ? gradeLabels[key] : key;
const gradeSources = { source_table: "原表", invalid: "等级无效", conflict: "等级冲突", project_default: "项目默认 · 待核" };
const sourceNames = {
  request: "本次要求", inherited: "沿用会话", project: "项目参数", project_memory: "已确认的项目记忆",
  annual_sum: "按年度上限合计",
};
const safetyLabels = ["需安全专项复核", "规划期抗滑待核", "正常", "缺抗滑指标待核"];

// A missing field on an archived receipt carries less information than an explicit null.
function planControls(m, view = {}) {
  const meta = { ...m.template_metadata, ...view.metadata };
  const panel = view.yearly_panel ?? m.yearly_panel ?? [];
  const origin = view.as_of_year ?? m.as_of_year ?? m.origin;
  const years = panel.length ? panel.map(r => r.year) :
    (view.years ?? m.years ?? []).map(r => r?.year ?? r);
  const horizon = view.horizon_years ?? m.horizon_years ?? m.library_years;
  if (!years.length && Number.isInteger(origin) && Number.isInteger(horizon)) {
    for (let i = 1; i <= horizon; i++) years.push(origin + i);
  }
  const total = Object.hasOwn(view, "total_budget_yuan") ? view.total_budget_yuan :
    Object.hasOwn(m, "total_budget_yuan") ? m.total_budget_yuan : m.effective_budget_yuan ?? m.budget_yuan;
  const caps = view.annual_caps_yuan ?? view.metadata?.annual_caps_yuan ?? m.annual_caps_yuan ?? meta.annual_caps_yuan;
  const source = view.annual_cap_sources ?? m.annual_cap_sources ?? meta.annual_cap_sources;
  const annual = years.map((year, i) => {
    const row = panel[i] ?? {};
    const raw = m.yearly_panel?.find(r => r.year === year) ?? m.years?.find(r => r?.year === year);
    const cap = numeric(row.cap_yuan) ? row.cap_yuan : Array.isArray(caps) && i < caps.length ? caps[i] :
      Object.hasOwn(row, "cap_yuan") ? row.cap_yuan : raw && Object.hasOwn(raw, "cap_yuan") ? raw.cap_yuan :
      m.annual_budget_yuan;
    const missing = cap === null ? (numeric(total) ? "受总包约束" : total === null ? "未设上限" : "待核") : "待核";
    return { year, cap, missing, source: sourceNames[source?.[i]] };
  });
  return { origin, years, total, annual, meta, totalSource: sourceNames[view.budget_source ?? m.budget_source],
    ancillary: view.include_ancillary_cost ?? m.include_ancillary_cost ?? meta.include_ancillary_cost };
}

function renderPlanControls(host, m, view = {}) {
  const { origin, years, total, annual, meta, totalSource, ancillary } = planControls(m, view);
  const period = years.length ? (years.length === 1 ? years[0] : `${years[0]}–${years.at(-1)}`) + ` 年（${years.length} 年）` : "待核";
  const amount = numeric(total) ? amountWan(total) : total === null ? "未设总额" : "待核";
  const budget = el("div", null, "plan-controls");
  if (m.forecast_release_version === "v3_6") {
    budget.append(forecastTrace(m), el("p", "规划采用无新增养护分项中位数，双轨区间仅供复核。"));
  }
  budget.append(el("p", `基年 ${origin ?? "待核"}　规划期 ${period}`),
    el("strong", `总预算上限　${amount}${numeric(total) ? `（${fmt(total)} 元）` : ""}${totalSource ? " · " + totalSource : ""}`),
    el("p", "各年资金上限"));
  const list = el("ul");
  for (const item of annual) {
    const value = numeric(item.cap) ? `${amountWan(item.cap)}（${fmt(item.cap)} 元）` : item.missing;
    list.append(el("li", `${item.year} 年 ${value}${item.source ? " · " + item.source : ""}`));
  }
  budget.append(annual.length ? list : el("p", "待核"),
    el("small", ancillary === true ? "附加费已计入" : ancillary === false ? "附加费未计入" : "附加费口径待核", "muted"));
  if ((view.solver_status ?? m.solver_status) === "time_limit_incumbent") {
    const gap = view.mip_gap ?? m.mip_gap;
    budget.append(el("p", "求解已达时限，保留当前可行方案。" +
      (numeric(gap) ? `相对最优性差距约 ${(100 * gap).toFixed(3)}%。` : "尚未证明最优。"), "muted"));
  }
  const counts = el("div", null, "plan-review-counts");
  const count = key => fmt(view[key] ?? view.metadata?.[key] ?? m[key] ?? meta[key] ?? "待核");
  counts.append(el("h4", "专项清单（全方案单元数，各类可重叠）"),
    kpis([["水泥路面单列", count("cement_isolated_units")], ["特殊构造物", count("special_structure_units")],
      ["质量隔离", count("quarantined_units")], ["安全复核", count("safety_review_units")]]));
  const statuses = view.safety_status_counts ?? view.metadata?.safety_status_counts ?? m.safety_status_counts ?? meta.safety_status_counts;
  if (statuses) counts.append(el("p", safetyLabels.map(key => `${key} ${fmt(statuses[key] ?? "待核")}`).join(" · "), "muted"));
  counts.append(el("small", "安全复核合计包含安全专项与规划期抗滑待核。缺抗滑指标另列，仍需补测。", "muted"));
  host.replaceChildren(budget, counts);
}

// Older libraries predate safety_status. Mirror the archived V4.1 screening matrix
// only for those rows. Funding and the absence of a flag never clear a missing test.
export function safetyStatus(row) {
  const yearly = (row.yearly || []).filter(Boolean);
  const indicators = [row, ...yearly];
  const grade = row.highway_grade_code || row.highway_grade;
  const applicable = ["expressway", "class_1", "高速公路", "一级公路"].includes(grade) &&
    ["asphalt", "cement", "沥青", "沥青路面", "水泥", "水泥路面", "水泥混凝土路面"].includes(row.pavement_type);
  const measured = [row.baseline_sri, row.baseline_pwi, row.sri_t, row.pwi_t, row.sri, row.pwi, row.SRI, row.PWI].filter(validScore);
  const low = value => validScore(value) && (numeric(row.skid_review_limit) ?
    value < row.skid_review_limit : applicable && value < 75);
  if (measured.some(low) || indicators.some(r => r.safety_recheck === true || r.poor_skid_resistance === true ||
      r.safety_status === safetyLabels[0] || r.demand_class === "安全专项复核" ||
      r.category === "安全专项复核" || String(r.l2_missing ?? "").includes("安全专项复核"))) return safetyLabels[0];
  if (indicators.some(r => r.safety_status === safetyLabels[1] || String(r.l2_missing ?? "").includes("规划期抗滑")) ||
      yearly.some(r => low(r.natural_sri) || low(r.natural_pwi))) return safetyLabels[1];
  return measured.length ? safetyLabels[2] : safetyLabels[3];
}
const workTotals = [
  [(r) => templateKm(r.preventive_km), "预防里程 (km)"],
  [(r) => templateWan(r.preventive_cost_yuan, r.preventive_wan_yuan), "预防费用 (万元)"],
  [(r) => templateKm(r.rehab_km), "修复里程 (km)"],
  [(r) => templateWan(r.rehab_cost_yuan, r.rehab_wan_yuan), "修复费用 (万元)"],
];

function templateTable(title, rows, columns, variant) {
  const wrap = table(rows, columns, variant);
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", title);
  return wrap;
}


export function preferredPlan(receipts) {
  const plans = receipts.filter(r => r.artifact_kind === "plan" && r.ok !== false);
  const eligible = plans.filter(r => {
    const m = metrics(r);
    return m.scheduled_sections > 0 && m.selected_available !== false && !m.is_counterfactual &&
      m.execution_mode !== "counterfactual";
  });
  return (eligible.at(-1) || plans.at(-1))?.artifact_id || null;
}

export function renderBaselineCheck(root, result) {
  const {unit, metric, forecast, plan, annual} = result;
  const changed = annual.some(row => row.max_gap > 1e-9);
  const score = value => numeric(value) ? fmt(value, 6) : "待核";
  const model = source => trackNames[source.model] || decayNames[source.model] || "本版未注明";
  const title = result.fully_matched ? "逐年自然路径一致" :
    changed ? "存在同桩自然预测差异" : "存在未配对或缺测，无法核全";
  root.append(el("h3", title), el("p", `预测范围 ${fmt(result.scope_count)} 个单元，严格配对 ${fmt(result.paired)} 个。` +
    "按评定单元编号、路线、方向、车道与起讫桩号核对。"),
    el("p", `预测采用${model(forecast)}，排程采用${model(plan)}。以该方案保存的自然路径为其规划依据。`, "muted"));
  if (unit) {
    const spot = [routeLabel(unit), status(unit.direction), unit.lane ? unit.lane + " 车道" : null,
      `${fmt(unit.start_m, 3)}–${fmt(unit.end_m, 3)} 米`].filter(Boolean);
    root.append(el("strong", spot.join(" · ")),
      el("p", `${forecast.year} 年 ${metric} 基期分，预测记录 ${score(unit.forecast_baseline)}，` +
        `方案记录 ${score(unit["baseline_" + metric.toLowerCase()])}。`));
  }
  if (annual.length) root.append(table(annual, [
    ["year","年份"], [r=>fmt(r.comparable),"可比单元"], [r=>fmt(r.unpaired),"未配对或无可比分"],
    [r=>fmt(r.length_m, 3),"可比长度（米）"], [r=>score(r.forecast), "预测 " + metric],
    [r=>score(r.natural), "方案自然 " + metric], [r=>score(r.max_gap),"最大绝对差"],
    ...(unit ? [[r=>score(r.post), "实施情景 "+metric], [r=>score(r.natural_sri),"自然 SRI"],
      [r=>score(r.natural_pwi),"自然 PWI"]] : []),
  ],"baseline-annual"));
  root.append(el("p", unit ? "实施情景单列，不参与自然路径差值计算。" :
    "两列均值只对同年度共同可评的单元按长度加权。最大差取逐单元绝对差，不使用均值相减。", "muted"));
  if (unit) {
    const threshold = numeric(unit.skid_review_limit) ? `本版抗滑筛查线为低于 ${score(unit.skid_review_limit)} 分。` : "";
    root.append(el("h4", unit.safety_status || "安全复核依据待核"),
      el("p", `基期 SRI ${score(unit.baseline_sri)}，PWI ${score(unit.baseline_pwi)}。${threshold}抗滑与 PCI 分开核查。`));
    if (unit.safety_review_years?.length) root.append(el("p", "规划期需核查年份　" + unit.safety_review_years.join("、")));
    if (unit.source_locator) root.append(el("p", "检测原表定位　" + unit.source_locator, "muted"));
    root.append(el("small", "模型预警不等于现场复测。复测结论须核对独立检测记录。", "muted"));
  }
}


export function artifactTitle(receipt) {
  const m = metrics(receipt);
  const base = artifactLabels[receipt.artifact_kind] || "本轮成果";
  const rows = numeric(receipt.l2_rows) ? ` · ${fmt(receipt.l2_rows)} 行` : "";
  if (["measured_query","forecast"].includes(receipt.artifact_kind)) {
    const metric = m.metric || m.selection_filters?.metric || receipt.artifact?.scope_summary?.metric;
    const sections = m.section_forecasts || [];
    const route = sections.length === 1 ? routeLabel(sections[0]) + " · " : "";
    return route + (metric ? metric + " " : "") + base + rows;
  }
  if (receipt.artifact_kind !== "plan") return base + rows;
  const h = m.horizon_years ?? m.library_years;
  const origin = m.as_of_year ?? m.origin;
  const term = numeric(origin) && numeric(h)
    ? (h === 1 ? `${origin + 1} 年度` : `${origin + 1}–${origin + h} 年`)
    : h ? `${h} 年期` : "试排";
  const cap = m.total_budget_yuan ?? m.effective_budget_yuan ?? m.budget_yuan;
  const target = m.funding_basis === "minimum" ? "最低资金反求" : null;
  return [term + "方案", target || (numeric(cap) ? "总限 " + amountWan(cap) : status(m.policy_mode)),
    numeric(m.scheduled_sections) ? `${fmt(m.scheduled_sections)} 段` : null,
    numeric(m.spend_yuan) ? "支出 " + amountWan(m.spend_yuan) : null].filter(Boolean).join(" · ");
}

function fundingReview(m) {
  const outcomes = {
    minimum_verified: "已验证最低名义资金", feasible_bound: "已找到达标方案，最低金额尚未证实",
    unresolved: "求解或价格待复核，最低金额未证",
    not_evaluable: "部分分组缺少可评里程，最低金额待核", cap_infeasible: "现有资金上限内无法达标",
    infeasible: "各年目标无法同时满足",
  };
  const box = el("section", null, "funding-review");
  const verified = m.funding_status === "minimum_verified";
  const review = m.template_metadata?.assessment;
  if (review) {
    const fees = review.funding, parts = review.coverage;
    box.append(el("h3", review.label + " · 按可评车道公里逐年核查"));
    if (numeric(fees.indicator_only_yuan)) {
      box.append(el("strong", "仅为路率所需新增工程费 " + money(fees.indicator_only_yuan)));
      if (!m.scheduled_sections) box.append(el("p", "零新增核查单已生成。保留专项复核，不生成空施工项目。"));
    }
    if (numeric(fees.base_yuan)) box.append(el("p", "放宽路率后保留原工程条件 " + money(fees.base_yuan)));
    if (numeric(fees.increment_yuan)) box.append(el("p", "同条件路率增量 " + money(fees.increment_yuan)));
    else if (fees.increment_bounds_yuan) box.append(el("p", "同条件路率增量范围 " + fees.increment_bounds_yuan.map(v=>money(v)).join(" 至 ")));
    box.append(el("p", `未评车道公里中，沥青缺项 ${fmt(parts.partial_m/1000,3)}，质量隔离 ${fmt(parts.quality_m/1000,3)}，水泥 ${fmt(parts.cement_m/1000,3)}，其他 ${fmt((parts.unclassified_m||0)/1000,3)}。`, "muted"));
    if (review.length_exceptions?.length) {
      box.append(el("p", `有 ${review.length_exceptions.length} 段因两端实体障碍物间距不足，按短段试排。请在导出明细的“施工前复核”列核对。`));
    }
    if (review.forecast?.matched_m) {
      const f=review.forecast;
      box.append(el("p", `${f.forecast_release_version === "v3_6" ? "首年规划合成值和预测中位数" : "首年双模型"}共同覆盖 ${fmt(f.matched_m/1000,3)} 车道公里，过线判定分歧 ${fmt(f.disagreement_m/1000,3)} 车道公里。详见导出明细。`));
    }
    box.append(table(review.years, [["year","年份"],[r=>fmt(r.natural_rate_pct,4),"无新增路率 (%)"],
      [r=>fmt(r.rate_pct,4),"试排后路率 (%)"],[r=>fmt(r.good_m,3),"计优车道米"],
      [r=>fmt(r.required_m,3),"最低要求车道米"],[r=>fmt(r.unknown_m/1000,3),"不可评车道公里"],
      [r=>numeric(r.natural_gross_lo_pct)?fmt(r.natural_gross_lo_pct,3)+" – "+fmt(r.natural_gross_hi_pct,3):"—","自然全清册界 (%)"],
      [r=>fmt(r.gross_lo_pct,3)+" – "+fmt(r.gross_hi_pct,3),"试排全清册界 (%)"]]));
    if (m.route_watch?.length) {
      const severe=m.route_watch.filter(x=>!x.upper_can_reach);
      box.append(el("h4","分路线复核 · 未设置分路线保底"));
      if (severe.length) box.append(el("p", "按本方案，以下部分管养段即使把未评里程全部计优，也不能达到同一路率要求。"));
      box.append(table(m.route_watch,[["year","年份"],["route_id","路线"],["management_unit","管养单位"],
        [r=>fmt(r.evaluated_m/1000,3),"可评车道公里"],[r=>fmt(r.unknown_m/1000,3),"未评车道公里"],
        [r=>numeric(r.rate_pct)?fmt(r.rate_pct,3):"待补测","可评路率 (%)"],
        [r=>fmt(r.gross_hi_pct,3),"全清册上界 (%)"],[r=>r.upper_can_reach?"建议复核":"上界未达","提示"]]));
    }
    box.append(el("p","以下金额含原有工程优先顺序及连片条件。标准优等率仍含等号，研究考核以本表为准。","muted"));
  }
  box.append(el("h3", outcomes[m.funding_status] || "逐年目标核查"));
  if (verified) box.append(el("strong", money(m.minimum_required_yuan)));
  if (m.funding_status === "feasible_bound") {
    box.append(el("p", `可行支出 ${money(m.spend_yuan)}，已证下界 ${money(m.funding_lower_bound_yuan)}，差额 ${money(m.funding_gap_yuan)}。`));
  } else if (!verified) {
    box.append(notice("表列费用只对应当前试排，不能用作达标资金。"));
  }
  box.append(el("p", "逐年按各组可评里程和安全优先约束核验。未评里程另列全网区间。单项上限可能无法同时达到。", "muted"));
  if (m.funding_constraints?.length) box.append(table(m.funding_constraints, [
    ["year","年份"], ["group","考核组"], [r => r.measure === "mean" ? "平均 PQI" :
      `${r.score_operator || "≥"}${fmt(r.cutoff)} 分路率（%）`,"指标"], [r => fmt(r.evaluated_m / 1000, 4),"有效车道公里"],
    [r => (r.rate_operator || "") + fmt(r.target, 6),"目标"], [r => fmt(r.baseline, 6),"无养护"],
    [r => fmt(r.achieved, 6),"实施后"], [r => fmt(r.shortfall, 6),"尚差分值或百分点"],
    [r => numeric(r.attainable) ? (r.ceiling_exact ? "可达上限 " : "理论上界 ") + fmt(r.attainable, 6) : "—","单项上限"],
    [r => fmt(r.gap, 6),"上限仍差"],
  ]));
  return box;
}

function priceReview(art, m, api) {
  const area = el("section", null, "price-comparison");
  area.append(el("p", "单价按本次方案封存。附属费、预处理与进场费分列，另见单元计价明细。", "muted"),
    table(m.applied_prices, [["method", "拟用工法"], [r => fmt(r.applied_yuan_m2), "主体采用价（元/㎡）"],
      ["basis", "选用依据"], [r => money(r.setup_yuan), "每段进场费"], ["units", "拟实施单元"]]));
  if (api.referencePrices) {
    const host = el("div");
    host.setAttribute("role", "status");
    const load = button("对照当前登记资料参考价", async () => {
      load.disabled = true;
      host.replaceChildren(el("p", "核对资料状态、适用范围与单价单位…"));
      try {
        const result = await api.referencePrices(art.artifact_id);
        const note = `仅列当前项目仍启用且成文年、可用年未晚于 ${result.reference_year} 年的同单位价格。同期先后与适用条件待核，未据此改价或训练。`;
        host.replaceChildren(el("p", note, "muted"));
        if (!result.matches.length) {
          host.append(notice("未找到能对应本版工法的明确元/㎡单价。请核对文件范围、可用年份和原表位置。"));
          return;
        }
        host.append(table(result.matches, [
          ["method","拟用工法"], [r => fmt(r.applied_yuan_m2), "方案采用价（元/㎡）"],
          ["document_method","资料原称"], [r => r.low===r.high?fmt(r.low):`${fmt(r.low)}–${fmt(r.high)}`,"资料参考价（元/㎡）"],
          [r => r.related ? "相关工法，需核材料与层厚" : "同名，适用性待核", "可比性"],
          [r => `${r.filename} · ${r.doc_id.slice(0,8)}`,"项目资料与短编号"], ["location","原文位置"],
          [r => [r.route,r.region,r.segment_id].filter(Boolean).join(" · ") || "全项目", "适用范围"],
          ["source_year","成文年"], ["available_year","可用年"],
          [r => r.ocr ? "需回看图像" : "原表取值", "核对方式"],
        ]));
      } catch (e) {
        host.replaceChildren(notice(e.message));
      } finally {
        load.disabled = false;
      }
    }, "action-button secondary");
    area.append(load, host);
  }
  return details("工法采用价与项目资料对照", area);
}


function planEvidence(m) {
  const area = el("section", null, "engineering-overview");
  if (m.funding_status) area.append(fundingReview(m));
  const distance = (n) => numeric(n) ? fmt(n, 4) + " km" : "待核";
  area.append(kpis([
    ["全项目实测管养里程", distance(m.project_managed_km), "同一路线各车道去重"],
    ["本次范围", distance(m.scoped_lane_km), "车道里程"],
    ["有效评定", distance(m.evaluated_km), "末年车道里程"],
    ["产生需求", distance(m.demand_km), "期内单元去重"],
    ["拟实施", distance(m.total_treated_km), "车道里程"],
    ["进场费合计", money(m.setup_yuan), "每个连续施工段计一次"],
  ]));
  if (m.managed_length_basis) area.append(el("p", m.managed_length_basis, "muted"));
  const prices = m.cost_breakdown;
  if (prices) area.append(details(`名义费用构成 · 拟实施 ${fmt(m.area_m2, 4)} ㎡`,
    table([prices], [
      [r => money(r.primary_yuan), "主体（元）"], [r => money(r.marking_yuan), "标线（元）"],
      [r => money(r.cleaning_yuan), "清扫（元）"], [r => money(r.setup_yuan), "进场（元）"],
      [r => numeric(r.pretreatment_yuan) ? money(r.pretreatment_yuan) : "待核量，未另计", "预处理"],
    ]), el("p", "逐单元合计到分，分项舍入尾差计入主体。", "muted")));

  if (m.verification_required_units) area.append(notice(`${fmt(m.verification_required_units)} 个拟安排单元须先核验结构、病害或工法适用性。详见“施工前复核”列。`));
  if (m.route_summary?.length) area.append(details(`分线工程量与支出 · ${m.route_summary.length} 个管养分段`,
    table(m.route_summary, [
      ["route_code","路线编码"], ["route_name","标准路线名"], ["assessed_units","评定单元"],
      ["scheduled_sections","连续施工段"], ["scheduled_units","拟实施单元"], ["preventive_units","预防单元"],
      ["rehab_units","修复单元"], [r => fmt(r.length_m, 3),"实际长度（米）"], [r => fmt(r.area_m2),"面积（㎡）"],
      [r => money(r.nominal_yuan),"名义支出（元）"],
    ])));
  if (m.group_assessments?.length) area.append(details("分年、分组核验目标与里程",
    table(m.group_assessments, [
      ["year","年份"], ["group","考核组"], ["units","评定单元"], ["evaluated_units","有综合分单元"],
      [r => fmt(r.evaluated_m),"可评长度（米）"], [r => fmt(r.unknown_m),"未评长度（米）"],
      [r => templateRate(r.good_rate_pct),"优良路率 ≥80"], [r => templateRate(r.excellent_rate_pct),"优等路率 ≥90"],
      ["rate_label","采用口径"], [r => templateRate(r.target_rate_pct),"路率目标"],
      [r => fmt(r.mean_pqi_exact ?? r.mean_pqi, 6),"里程加权平均 PQI"], ["target_mean_pqi","平均分目标"],
    ])));
  return area;
}


function templateOverview(view, m) {
  const board = el("div");
  const annual = "年度目标与资金控制看板";
  const reporting = "行政上报口径汇总表";
  const panel = view.yearly_panel || [];
  const caps = new Map(planControls(m, view).annual.map(row => [row.year, row]));
  const reported = panel[0]?.metric ?? view.metadata?.metric ?? view.metric ?? m.metric;
  const metric = ["MQI", "PCI"].includes(reported) ? reported : "PQI";
  const meanKey = `mean_${metric.toLowerCase()}`;
  const admin = view.admin_summary || {};
  const totals = [...(Array.isArray(admin) ? admin : admin.rows || [])];
  if (admin.grand_total) totals.push({ ...admin.grand_total, management_unit: "全网合计" });
  const attainment = (r) => {
    const value = r.kpi_status ?? (r.target_met == null ? "undetermined" : r.target_met ? "pass" : "fail");
    return badge(kpiStatus(value), value === "pass" ? "" : "warn");
  };
  board.append(el("h3", annual), templateTable(annual, panel, [
    ["year", "年份"], [r => templateRate(r.good_rate_pct), "优良路率 ≥80"],
    [r => templateRate(r.excellent_rate_pct), "优等路率 ≥90"], ["rate_label", "本次考核口径"],
    [(r) => templateRate(r.rate_pct), "实际路率"], [(r) => templateRate(r.target_rate_pct), "目标路率"],
    [attainment, "全网达标状态"], [r => r.evaluated_target_met == null ? "—" :
      r.evaluated_target_met ? "已达到" : "未达到", "可评里程反求目标"], [(r) => templateBounds(r.rate_lo_pct, r.rate_hi_pct), "路率上下界 (%)"],
    [(r) => templateRate(r.coverage_pct), "评定覆盖率"],
    [(r) => fmt(r[meanKey + "_exact"] ?? r[meanKey], 6), `平均 ${metric}`], [(r) => fmt(r[`target_${meanKey}`]), `目标 ${metric}`],
    [(r) => templateBounds(r.mean_lo, r.mean_hi), `${metric} 上下界`],
    [(r) => numeric(r.trigger_pqi) ? r.threshold_summary : numeric(r.trigger_pci) ? `PCI ≤ ${fmt(r.trigger_pci)}` : status(r.threshold_summary), "治理阈值"],
    [(r) => {
      const item = caps.get(r.year);
      return numeric(item.cap) ? fmt(item.cap / 10000, 6) : item.missing;
    }, "年度上限 (万元)"],
    [(r) => templateWan(r.spend_yuan, r.spend_wan_yuan), "名义支出 (万元)"],
    [r => money(r.present_value_yuan), "折现现值（元）"], [r => money(r.setup_yuan), "进场费（元）"],
    ["sections","连续施工段"], ["treated_units","实施单元"], [r => fmt(r.evaluated_m),"有效评定（米）"],
    [r => fmt(r.unknown_m),"未评定（米）"],
    ...(panel.some(r => numeric(r.poor_opening_m)) ? [["poor_opening_m","期初次差路（米）"],
      ["poor_new_m","当年新增（米）"], ["poor_remaining_m","期末剩余（米）"]] : []),
    [(r) => r.additional_budget_needed_yuan == null ? "未反演"
      : r.additional_budget_needed_yuan === "infeasible" ? "不可达"
      : templateWan(r.additional_budget_needed_yuan), "资金缺口 (万元)"],
    [(r) => fmt(r.shortfall_pp, 3), "路率缺口 (百分点)"],
    [(r) => templateKm(r.shortfall_km), "里程缺口 (km)"], ...workTotals,
  ], "decision-annual"));
  if (m.extrapolated_after_year != null) {
    board.append(notice(`${m.extrapolated_after_year} 年后的路况按已有预测趋势外推，需结合后续检测复核。`));
  }
  board.append(el("h3", reporting), totals.length ? templateTable(reporting, totals, [
    ["management_unit", "管养单位"], ["admin_class", "行政类别"], ["highway_grade", "公路技术等级"],
    [(r) => templateKm(r.total_km), "本次范围车道里程 (km)"], [(r) => templateKm(r.treated_km), "养护里程 (km)"],
    [(r) => templateWan(r.spend_yuan, r.spend_wan_yuan), "养护资金 (万元)"],
    [(r) => templateRate(r.coverage_pct), "养护占比"], ...workTotals,
  ], admin.grand_total ? "decision-admin with-total" : "decision-admin") : notice("本方案暂无可汇总的路段。"));
  return board;
}

const verificationLabels = {
  rut_depth_mm: "车辙深度", original_asphalt_thickness_mm: "原沥青层厚度",
  distress_within_recycling_depth: "病害是否位于再生深度内", recycling_depth_mm: "再生深度",
  base_intact: "基层完好性", structural_strength_adequate: "结构强度", dual_point_coring_completed: "双点取芯",
  pssi: "路面结构强度指数", untreated_heavy_deformation: "重度变形处治情况",
  untreated_severe_crack_or_pothole: "重度裂缝或坑槽处治情况",
};

function templateVerification(row) {
  const gaps = Array.isArray(row.l2_missing) ? row.l2_missing : [row.l2_missing].filter(Boolean);
  if (!gaps.length) return row.l2_verified === true ? "已核验" : "待核验";
  const labels = gaps.map((key) => Object.hasOwn(verificationLabels, key) ? verificationLabels[key] : status(key));
  return `待核验，需补充${list(labels)}`;
}

function templateSchedule(title, rows, years) {
  const columns = [
    [(r) => [r.route_code ?? r.route_id ?? r.route, r.route_name].filter(Boolean).join(" · "), "路线"],
    [(r) => [r.start_stake, r.end_stake].filter(Boolean).join("–"), "起讫桩号"],
    [(r) => status(r.direction), "方向"], ["lane", "车道"], [(r) => gradeLabel(r.highway_grade), "公路技术等级"],
    [(r) => r.grade_source === "route_inferred_l1" ? "按高速编号/名称预填，可修改 · 待确认" :
      r.grade_source === "engineer_confirmed" ? "工程师已确认" : r.grade_note || gradeSources[r.grade_source] || "待核", "等级依据"],
    [(r) => fmt(r.length_m), "长度 (m)"], ["scheduled_year", "实施年份"],
    [(r) => {
      const value = safetyStatus(r);
      return badge(value, value === "正常" ? "" : "warn");
    }, "安全复核"],
    [(r) => list(r.safety_review_years), "需复核年份"],
    ["construction_section_id", "连续施工段编号"], ["scheduled_method_name", "拟用工法或状态"],
    ["verification_note", "施工前复核"], ["verification_priority", "补测优先级"],
    [templateVerification, "项目级核验与待补项"],
    ["distress_summary", "主要病害"], ["structure_status", "结构资料状态"],
    [r => fmt(r.surface_thickness_cm), "面层厚度（厘米）"], [r => fmt(r.base_thickness_cm), "基层厚度（厘米）"],
    [r => r.is_special ? "专项核验" : r.is_special === false ? "无专项标识" : "待核", "桥隧与特殊结构"],
    [r => ({asphalt:"沥青混凝土",cement:"水泥混凝土"})[r.pavement_type] || "待核", "路面类型"],
    ...["mqi","pqi","pci","rqi","rdi","pbi","sri","pwi"].map(k => [r => fmt(r["baseline_" + k]), "现状 " + k.toUpperCase()]),
    [r => fmt(r.rut_depth_mm), "车辙深度（毫米）"], [r => fmt(r.width_m, 4), "折算宽度（米）"],
    [r => fmt(r.area_m2), "面积（㎡）"], ["area_source", "面积依据"],
    [r => fmt(r.base_price_yuan_m2), "主体单价（元/㎡）"], [r => fmt(r.marking_yuan_m2), "标线（元/㎡）"],
    [r => fmt(r.cleaning_yuan_m2), "清扫（元/㎡）"],
    [r => numeric(r.pretreatment_yuan_m2) ? fmt(r.pretreatment_yuan_m2) : r.pretreatment_note, "预处理（元/㎡）"],
    ["mobilizations", "进场次数"], [r => money(r.setup_yuan), "本行进场费（元）"],
    [r => money(r.nominal_yuan ?? r.total_spend_yuan), "名义支出（元）"],
    [r => money(r.present_value_yuan), "折现现值（元）"],
    [r => fmt(r.implementation_pqi), "实施当年养后 PQI"], ["source_locator", "检测原表定位"],
    ["distress_source_locator", "病害原表定位"], ["structure_source_locator", "结构原表定位"],
  ];
  for (const [i, year] of years.entries()) {
    const record = (r) => r.yearly?.[i]?.year === year ? r.yearly[i] : r.yearly?.find((y) => y.year === year);
    columns.push(
      [(r) => fmt(record(r)?.initial_pci), `${year}年 初始 PCI`],
      [(r) => record(r)?.demand_class, `${year}年 养护需求`],
      [(r) => record(r)?.action_name, `${year}年 养护措施`],
      [(r) => fmt(record(r)?.treated_length_m), `${year}年 里程 (m)`],
      [(r) => templateWan(record(r)?.spend_yuan), `${year}年 费用 (万元)`],
      [(r) => fmt(record(r)?.post_pci), `${year}年 养后 PCI`],
    );
  }
  columns.push([(r) => fmt(r.yearly?.at(-1)?.post_pqi ?? r.end_pqi), "期末 PQI"],
    [(r) => fmt(r.yearly?.at(-1)?.post_mqi ?? r.end_mqi), "期末 MQI"], ["end_pqi_grade", "期末等级"]);
  return templateTable(title, rows, columns, "decision-schedule");
}

const validScore = (v) => numeric(v) && v >= 0 && v <= 100;

// Aggregates come from the filtered library before paging. For old previews we
// can still display a single scheduled row, but never label it a network mean.
export function decisionTrajectorySeries(view, metric = "PQI", scope = "all") {
  const summary = view.trajectory_summary ?? view;
  const source = typeof scope === "string" ? summary[scope] : scope;
  const key = metric.toLowerCase();
  const base = source?.[`baseline_${key}`];
  const origin = summary.as_of_year ?? view.as_of_year;
  const points = new Map();
  for (const p of source?.yearly ?? []) {
    if (Number.isInteger(p?.year) && (!Number.isInteger(origin) || p.year > origin)) points.set(p.year, p);
  }
  const yearly = [...points.values()].sort((a, b) => a.year - b.year).map((p) => {
    const natural = p[`natural_${key}`], post = p[`post_${key}`];
    return { year: p.year, natural: validScore(natural) ? natural : null, post: validScore(post) ? post : null,
      gain: validScore(natural) && validScore(post) ? post - natural : null,
      action: p.year === source.scheduled_year ? unwrapUntrusted(source.scheduled_method_name || p.action_name) : "",
      treatedKm: p.treated_km, treatedUnits: p.treated_units };
  });
  return { metric, originYear: Number.isInteger(origin) ? origin : null, baseline: validScore(base) ? base : null,
    scheduledYear: source?.scheduled_year, yearly, available: yearly.some((p) => numeric(p.gain)) };
}

function trajectorySvg({ metric, originYear, baseline, scheduledYear, yearly }, label) {
  const svg = svgNode("svg", { class: "svg-chart decision-trajectory-svg", viewBox: "0 0 580 263",
    role: "img", "aria-label": `${label} · ${metric} 无养护自然衰减与实施方案逐年对照` });
  const hasBase = numeric(baseline) && Number.isInteger(originYear);
  const points = hasBase ? [{ year: originYear, natural: baseline, post: baseline, gain: 0 }, ...yearly] : yearly;
  const first = points[0].year, last = points.at(-1).year;
  const top = 42, bottom = 225, left = 54, right = 554;
  const x = (yr) => first === last ? (left + right) / 2 : left + (right - left) * (yr - first) / (last - first);
  const scores = points.flatMap((p) => [p.natural, p.post]).filter(numeric);
  const { low, high, step, y } = chartScale(scores, top, bottom);
  const treatment = yearly.find((p) => p.year === scheduledYear && numeric(p.gain));
  svg.append(svgNode("text", { x: left - 10, y: 23, "text-anchor": "end", class: "chart-axis-title" }, metric));
  for (let tick = low; tick <= high; tick += step) {
    svg.append(svgNode("line", { x1: left, x2: right, y1: y(tick), y2: y(tick),
      stroke: "#d5dfe6", "stroke-dasharray": "3 4" }),
      svgNode("text", { x: left - 10, y: y(tick) + 4, "text-anchor": "end" }, fmt(tick)));
  }
  let previous = -Infinity;
  for (const p of points) {
    const cx = x(p.year);
    if (p.year !== last && (cx - previous < 48 || x(last) - cx < 48)) continue;
    svg.append(svgNode("text", { x: cx, y: bottom + 24, "text-anchor": "middle" }, p.year));
    previous = cx;
  }
  // A single intervention rises at t*, without drawing a gain in the preceding year.
  const coords = (p, key) => `${x(p.year).toFixed(2)} ${y(p[key]).toFixed(2)}`;
  const edge = (group, key) => group.flatMap((p, i) =>
    key === "post" && i && p === treatment ? [coords(p, "natural"), coords(p, key)] : [coords(p, key)]).join(" L");
  for (const group of contiguous(points.filter((p) => numeric(p.gain)))) {
    if (group.length < 2) continue;
    const d = `M${edge(group, "post")} L${edge([...group].reverse(), "natural")} Z`;
    svg.append(svgNode("path", { d, class: "trajectory-gain", fill: "#24a276", "fill-opacity": .15 }));
  }
  if (treatment) {
    const cx = x(scheduledYear);
    const method = treatment.action || "拟实施养护";
    const short = method.length > 19 ? method.slice(0, 18) + "…" : method;
    const label = `${scheduledYear}年 · ${short} ${signedScore(treatment.gain)}分`;
    svg.append(svgNode("line", { class: "trajectory-guide", x1: cx, x2: cx, y1: 33, y2: bottom,
      stroke: "#618979", "stroke-dasharray": "3 4" }),
      svgNode("text", { class: "trajectory-annotation", x: (left + right) / 2, y: 23, "text-anchor": "middle" }, label));
  }
  for (const key of ["post", "natural"]) {
    const natural = key === "natural", color = natural ? "#526b89" : "#087f60";
    const name = natural ? "无养护自然衰减" : "实施方案";
    for (const group of contiguous(points.filter((p) => numeric(p[key])))) {
      if (group.length < 2) continue;
      svg.append(svgNode("path", { class: `trajectory-${key}`, d: `M${edge(group, key)}`,
        stroke: color, "stroke-width": natural ? 2.2 : 3, fill: "none", "stroke-linejoin": "round",
        ...(natural ? { "stroke-dasharray": "7 5" } : {}) }));
    }
    for (const p of yearly.filter((p) => numeric(p[key]))) {
      const marker = svgNode("circle", { cx: x(p.year), cy: y(p[key]), r: natural ? 3.5 : 4.6,
        stroke: natural ? color : "#fff", fill: natural ? "#fff" : color, "stroke-width": 1.7 });
      marker.append(svgNode("title", {}, `${p.year} 年　${name}　${metric} ${fmt(p[key])}`));
      svg.append(marker);
    }
  }
  if (treatment) {
    const cx = x(scheduledYear);
    svg.append(svgNode("line", { class: "trajectory-jump", x1: cx, x2: cx, y1: y(treatment.natural),
      y2: y(treatment.post), stroke: "#087f60", "stroke-width": 3 }));
  }
  if (hasBase) {
    const dot = svgNode("circle", { class: "trajectory-base", cx: x(originYear), cy: y(baseline),
      r: 5.4, fill: "#356fa1", stroke: "white", "stroke-width": 2 });
    dot.append(svgNode("title", {}, `现状基期　${originYear} 年　${metric} ${fmt(baseline)}`));
    svg.append(dot);
  }
  return svg;
}

export function buildDecisionTrajectoryChart(view) {
  const summary = view.trajectory_summary ?? view;
  const scopes = new Map();
  function add(value, label, source) {
    const PQI = decisionTrajectorySeries(view, "PQI", source);
    const PCI = decisionTrajectorySeries(view, "PCI", source);
    if (PQI.available || PCI.available) scopes.set(value, { label, PQI, PCI });
  }
  add("all", `当前筛选全网均值（共 ${fmt(summary.total_units, 0)} 段）`, "all");
  add("treated_only", `已安排养护路段均值（${fmt(summary.treated_units, 0)} 段）`, "treated_only");
  const seen = new Set();
  for (const row of [...(summary.treated_samples || []), ...(view.unit_schedule || [])]) {
    if (row.scheduled_year == null) continue;
    const stakes = [row.start_stake, row.end_stake].map(unwrapUntrusted).filter(Boolean).join("–");
    const parts = [row.route_id ?? row.route, stakes, status(row.direction), row.lane, row.segment_id, row.scheduled_year];
    const id = JSON.stringify(parts);
    if (seen.has(id)) continue;
    seen.add(id);
    const label = parts.slice(0, -1).map(unwrapUntrusted).filter(Boolean).join(" · ");
    add(`segment-${seen.size}`, `${row.scheduled_year} 年 · ${label || "路段 " + seen.size}`, row);
  }
  if (!scopes.size) return notice("当前明细缺少可配对的无养护与实施方案预测，仍可查看逐年安排。");
  const figure = el("figure", null, "forecast-figure decision-trajectory");
  const caption = el("figcaption", null, "chart-key");
  const header = el("div", null, "forecast-heading");
  const scope = el("select", null, "forecast-scope trajectory-scope");
  scope.setAttribute("aria-label", "养护轨迹范围");
  for (const [key, item] of scopes) scope.append(new Option(item.label, key));
  scope.value = scopes.keys().next().value;
  const toggle = el("div", null, "trajectory-toggle");
  toggle.setAttribute("role", "group");
  toggle.setAttribute("aria-label", "养护轨迹指标");
  let metric = "PQI";
  const buttons = ["PQI", "PCI"].map((name) => button(name, () => { metric = name; redraw(); }, "trajectory-metric"));
  toggle.append(...buttons);
  header.append(el("strong", "养护方案对照"), toggle);
  const legend = el("div", null, "chart-legend");
  const content = el("div", null, "forecast-content");
  content.setAttribute("aria-live", "polite");
  caption.append(header, scope, legend);
  figure.append(caption, content);
  function redraw() {
    const selected = scopes.get(scope.value);
    scope.title = selected.label;
    if (!selected[metric].available) metric = selected.PQI.available ? "PQI" : "PCI";
    for (const control of buttons) {
      control.disabled = !selected[control.textContent].available;
      control.setAttribute("aria-pressed", String(control.textContent === metric));
    }
    const series = selected[metric];
    const single = series.scheduledYear != null;
    legend.replaceChildren();
    if (numeric(series.baseline) && series.originYear != null) {
      legend.append(el("span", `现状基期 ${series.originYear} 年 ${fmt(series.baseline)}`, "legend-item legend-base"));
    }
    legend.append(el("span", "无养护自然衰减", "legend-item legend-natural"),
      el("span", "实施方案（实施年跃升 + 新基线再衰减）", "legend-item legend-post"));
    const gain = (p) => numeric(p.gain) ? el("span", signedScore(p.gain),
      `forecast-delta ${p.gain > 0 ? "positive" : p.gain < 0 ? "negative" : "neutral"}`) : "—";
    const action = (p) => single ? (p.action || "—") : numeric(p.treatedKm) ? `${fmt(p.treatedKm, 3)} km` : "—";
    content.replaceChildren(trajectorySvg(series, selected.label),
      table(series.yearly, [["year", "年份"], [(p) => fmt(p.natural), "无养护自然预测"],
        [(p) => fmt(p.post), "实施方案预测"], [gain, "养护增益"], [action, single ? "拟实施措施" : "实施里程"]],
      "forecast-annual trajectory-annual"),
      el("p", `${single ? "" : "均值按有效路段长度加权。"}养护增益为同年两条预测路径之差，供方案比较。`, "muted"));
  }
  scope.addEventListener("change", redraw);
  redraw();
  return figure;
}

function renderTemplate(root, art, api, summary) {
  const m = metrics(art);
  const title = "养护项目库逐年滚动明细";
  const section = el("section", null, "decision-template");
  const overview = el("div");
  const trajectory = el("div");
  const grid = el("div");
  const controls = el("div", null, "page-controls");
  const toggle = el("input");
  toggle.type = "checkbox";
  const filter = el("label", null, "decision-treated");
  filter.append(toggle, el("span", "仅看安排养护路段"));
  const year = el("select");
  year.setAttribute("aria-label", "按实施年份筛选");
  const routes = m.route_summary || [];
  const route = el(routes.length ? "select" : "input");
  if (routes.length) {
    route.append(new Option("全部管养分段", ""));
    for (const r of routes) route.append(new Option([r.route_code,r.route_name].filter(Boolean).join(" · "), r.route));
  } else {
    route.type = "search";
    route.placeholder = "路线编号";
  }
  route.setAttribute("aria-label", "按路线编号筛选");
  const label = el("span", null, "page-label");
  label.setAttribute("role", "status");
  const size = 15;
  let offset = 0, revision = 0;
  let years;
  const prev = button("上一页", () => load(offset - size));
  const next = button("下一页", () => load(offset + size));
  for (const input of [toggle, year, route]) input.addEventListener("change", () => load(0));
  controls.append(filter, year, route, prev, next, label);
  section.append(overview, el("h3", title), controls, trajectory, grid);
  root.append(section);

  function show(view, start) {
    if (!years) {
      years = view.yearly_panel?.length ? view.yearly_panel.map((r) => r.year) : view.years;
      year.append(new Option("全部实施年份", ""));
      for (const y of years) year.append(new Option(`${y} 年`, String(y)));
      overview.replaceChildren(templateOverview(view, m));
      renderPlanControls(summary, m, view);
    }
    offset = start;
    const rows = view.unit_schedule;
    const total = view.total ?? rows.length;
    prev.disabled = start <= 0;
    next.disabled = start + size >= total;
    label.textContent = total ? `展示 ${start + 1}–${start + rows.length} 行 / 筛选后共 ${fmt(total)} 个评定单元` : "共 0 个评定单元";
    trajectory.replaceChildren(...(total ? [buildDecisionTrajectoryChart(view)] : []));
    grid.replaceChildren(rows.length ? templateSchedule(title, rows, years) : notice("没有符合筛选条件的路段。"));
  }

  function localPage(params) {
    const units = m.unit_schedule || art.l2_preview || [];
    const rows = units.filter((row) => (!params.treated_only || row.scheduled_year != null) &&
      (!params.year || row.scheduled_year === params.year) &&
      (!params.route || (row.route_id ?? row.route) === params.route));
    const filtered = params.treated_only || params.year || params.route;
    show({ ...m, trajectory_summary: filtered ? null : m.trajectory_summary,
      total: rows.length, unit_schedule: rows.slice(params.offset, params.offset + size) }, params.offset);
    if (art.l2_rows > units.length) label.textContent += " · 仅显示本地预览";
  }

  async function load(start) {
    const request = ++revision;
    const params = { offset: Math.max(0, start), limit: size, treated_only: Boolean(toggle.checked) };
    if (year.value) params.year = Number(year.value);
    if (route.value?.trim()) params.route = route.value.trim();
    prev.disabled = next.disabled = true;
    label.textContent = "正在读取方案…";
    trajectory.replaceChildren();
    grid.setAttribute("aria-busy", "true");
    try {
      if (api.templateView) {
        const view = await api.templateView(art.artifact_id, params);
        if (request === revision) show(view, params.offset);
      } else {
        localPage(params);
      }
    } catch (error) {
      if (request !== revision) return;
      if (m.yearly_panel?.length && params.offset === 0) {
        localPage(params);
      } else {
        label.textContent = "方案读取失败";
        grid.replaceChildren();
      }
      grid.append(notice(error.message), button("重新读取", () => load(params.offset)));
    } finally {
      if (request === revision) grid.removeAttribute("aria-busy");
    }
  }
  load(0);
}


function libraryLink(title, href) {
  const a = el("a", title, "action-button secondary compact");
  a.href = href;
  a.download = "";
  return a;
}

function changesView(host, diff, base) {
  const summary = Object.entries(diff.counts).map(([key, n]) =>
    `${key} ${fmt(n)} 个区间（${fmt(diff.length_m[key] / 1000, 3)} 车道公里）`);
  host.append(el("h4", `名义支出净变化 ${money(diff.spend_change_yuan)}`),
    table(diff.annual, [["year", "实施年"], [r => money(r.previous_yuan), "原支出"],
      [r => money(r.current_yuan), "调整后"], [r => money(r.delta_yuan), "增减"]]),
    el("p", summary.join(" · ") || "两版的安排与名义支出一致。"));
  if (!diff.count) return;
  host.append(el("p", `按同一路线、方向、车道和桩号拆分对照。共 ${fmt(diff.count)} 个变更区间，展示前 ${diff.rows.length} 个。` +
    "跨年并换工法时，按前移或延后计数。转入储备表示原安排在新版中未列入施工。", "muted"),
    libraryLink("导出完整变更对照 CSV", `/api/v6${base}.csv`),
    table(diff.rows, [["change", "调整"], [r => r.route_name || r.route_id, "路线"],
      [r => `${status(r.direction)} · ${r.lane}`, "方向与车道"], [r => `${r.start_m}–${r.end_m}`, "桩号（米）"],
      ["previous_section", "原施工段"], ["current_section", "新施工段"],
      ["previous_year", "原计划年"], ["current_year", "调整年"], ["previous_method", "原工法"],
      ["current_method", "现工法"], [r => money(r.delta_yuan), "增减（元）"]]));
}

function revisionControls(item, base, api, refresh) {
  const latest = item.roll_forward;
  const origin = latest?.origin ?? item.origin;
  const available = Math.min(item.horizon-1, item.origin+item.horizon-origin);
  const fields = el("div", null, "revision-fields");
  const issue = el("div");
  issue.setAttribute("role", "status");
  const mode = el("select");
  mode.setAttribute("aria-label", "续编方式");
  mode.append(new Option("全新重编 · 允许调整全部年份", "0"));
  for (let i = 1; i <= available; i++) {
    mode.append(new Option(`锁定至 ${origin + i} 年 · 仅续编后续年份`, String(i)));
  }
  mode.value = latest ? "0" : "1";
  const field = (label, value) => {
    const control = el("input");
    control.type = "number";
    control.min = "0";
    control.step = "any";
    control.value = numeric(value) ? String(value / 1e4) : "";
    control.placeholder = "不单设";
    control.setAttribute("aria-label", label);
    const box = el("label", label, "field");
    box.append(control);
    fields.append(box);
    return control;
  };
  const total = field("总上限（万元）", latest ? null : item.total_budget_yuan);
  const caps = item.yearly_panel.map((year, i) => field(`${origin+i+1} 年上限（万元）`, latest ? null : (item.annual_caps_yuan?.[i] ?? year.cap_yuan)));
  const expected = {expected_data_version: latest?.expected_data_version ?? item.data_version,
    expected_parameter_version: latest?.expected_parameter_version ?? item.parameter_version};
  const hint = el("p", null, "muted");
  const amount = (input) => {
    if (input.validity?.badInput || !input.checkValidity()) throw new Error("金额须为非负数，可留空。");
    return input.value.trim() ? Math.round(Number(input.value) * 1e6) / 100 : null;
  };
  let revision = 0;
  function changed() {
    revision++;
    issue.replaceChildren();
    const count = Number(mode.value);
    const sum = caps.every(c => c.value !== "") ? caps.reduce((v,c) => v + Number(c.value), 0) : null;
    hint.textContent = (count ? `保留前 ${count} 年的安排、工法与支出，空档也不补排。` : "所有年份重新优化，首年也可能变化。") +
      (numeric(sum) ? `分年上限合计 ${fmt(sum)} 万元。` : "年度空白表示受总包约束。") +
      "原版保持不变，试排后可另存。锁定只用于情景测算。" +
      (latest ? "以新检测为起点。已过年份不推定完工，预算须按新规划期核对。锁定仅限重叠的未来年份。" : "");
  }
  mode.addEventListener("change", changed);
  fields.addEventListener("input", changed);
  changed();
  const run = button("试排并查看变更", async () => {
    if (run.disabled) return;
    const rev = ++revision;
    run.disabled = true;
    issue.replaceChildren(el("p", "正在复核单元、优化余下年份并核对支出…"));
    try {
      const result = await api.revision(`${base}/revise`, {...expected, ...(latest ? {rebase_to_latest:true} : {}), lock_years: Number(mode.value),
        total_budget_yuan: amount(total), annual_caps_yuan: caps.map(amount)});
      if (rev !== revision) return;
      const {summary: s, draft_id: draft} = result;
      issue.replaceChildren(el("p", `${s.locked_through_year ? "锁定至 " + s.locked_through_year + " 年" : "全新重编"} · ${s.scheduled_sections} 个连续施工段 · 名义支出 ${money(s.spend_yuan)} · ${solveLabel(s)}`));
      const message = el("div", null, "library-message");
      const save = button("确认另存为新版本", async () => {
        if (save.disabled || rev !== revision) return;
        save.disabled = true;
        try {
          const saved = await api.revision(`${base}/save_revision`, {...expected, draft_id: draft});
          await refresh(`已另存为 ${saved.library_id.slice(-8)}，原版 ${item.id.slice(-8)} 已保留。`);
        } catch (error) {
          message.replaceChildren(notice(error.message));
          save.disabled = false;
        }
      }, "action-button");
      save.disabled = !s.scheduled_sections;
      issue.append(save, message);
      changesView(issue, result.changes, `${base}/changes/${draft}`);
    } catch (error) {
      if (rev === revision) issue.replaceChildren(notice(error.message));
    } finally {
      run.disabled = false;
    }
  }, "action-button");
  return details(latest ? `按 ${origin} 年新检测续编` : "锁定前期续编 / 全新重编", mode, fields, hint, run, issue);
}

function solveLabel(m) {
  if (m.solver_status === "time_limit_incumbent") {
    return "限时可行解" + (numeric(m.mip_gap) ? ` · 最优性差距 ${fmt(100 * m.mip_gap, 5)}%` : "");
  }
  return m.solver_status === "certified" ? "已完成优化核验" : "试排结果";
}

function sectionCheck(base, api) {
  const bar = el("form", null, "library-bar");
  const search = el("input");
  search.type = "search";
  search.maxLength = 100;
  search.placeholder = "段号、路线、桩号或核查事项";
  search.setAttribute("aria-label", "筛选施工段核查结果");
  const run = el("button", "核查全部拟安排单元", "action-button secondary");
  run.type = "submit";
  const results = el("div", null, "section-check-results");
  results.setAttribute("role", "status");
  const path = `${base}/section_audit`;
  bar.append(search, run, libraryLink("导出全部施工段汇总 CSV", `/api/v6${path}.csv`));
  let revision = 0;
  const load = async (offset = 0) => {
    const rev = ++revision;
    run.disabled = true;
    results.replaceChildren(el("p", "正在核对全部拟安排单元和施工段…"));
    try {
      const query = search.value.trim();
      const r = await api.revision(`${path}?${new URLSearchParams({query,offset,limit:20})}`);
      if (rev !== revision) return;
      const shortest = r.shortest;
      results.replaceChildren(
        el("p", r.renewal_actions ?
          `本版共 ${fmt(r.rows)} 行，拟安排 ${fmt(r.physical_scheduled)} 个单元、${fmt(r.sections)} 个施工段。累计 ${fmt(r.scheduled)} 单元次，其中寿命到期后再次处治 ${fmt(r.renewal_actions)} 单元次。位置不全 ${fmt(r.scheduled-r.positioned)} 个，缺段号 ${fmt(r.unassigned_units)} 个。` :
          `本版共 ${fmt(r.rows)} 行，拟安排 ${fmt(r.scheduled)} 个单元、${fmt(r.sections)} 个施工段。已按路线、方向、车道和桩号核对 ${fmt(r.positioned)} 个单元，位置不全 ${fmt(r.scheduled-r.positioned)} 个，缺段号 ${fmt(r.unassigned_units)} 个。`),
        el("p", `重叠涉及 ${fmt(r.overlap_units)} 个单元，其中跨年 ${fmt(r.cross_year_units)} 个。同桩重复 ${fmt(r.duplicate_units)} 个，非百米 ${fmt(r.nonstandard_units)} 个。段内断点 ${fmt(r.gap_sections)} 段，信息不一致 ${fmt(r.inconsistent_sections)} 段。`),
        el("p", shortest ? `可核连续长度 ${fmt(r.continuous_sections)} 段，最短 ${fmt(shortest.length_m,3)} 米，${shortest.section} · ${shortest.route} ${shortest.name || ""} ${shortest.direction} ${shortest.lane} 车道 ${shortest.start}–${shortest.end}。` : "暂无可核连续长度的施工段。"),
        el("p", `面积 ${area(r.area_m2)}，名义支出 ${money(r.cash)}，其中进场费 ${money(r.setup)}。特殊构造物 ${fmt(r.special_units)} 个，待项目级复核 ${fmt(r.pending_units)} 个。区间检查不代替现场核验或审批。`),
      );
      if (!r.counts_match || !r.cost_matches) results.append(notice("施工段数、单元数或金额与存库摘要未能对平，请核对原版。"));
      const last = offset + r.items.length;
      results.append(el("p", `上方为全表核查。下方匹配 ${fmt(r.matches)} 段${r.matches ? `，当前展示第 ${offset+1}–${last} 段` : ""}。`, "muted"));
      if (r.items.length) {
        results.append(table(r.items, [
          ["section", "施工段编号"], ["year", "实施年"], ["route", "路线"], ["name", "管养分段"],
          ["direction", "方向"], ["lane", "车道"], ["start", "起点"], ["end", "终点"], ["method", "工法"],
          ["units", "单元"], [a => fmt(a.length_m, 3), "连续长度（米）"], [a => area(a.area_m2), "面积"],
          ["mobilizations", "进场次数"], [a => money(a.setup), "进场费"], [a => money(a.cash), "名义支出"],
          ["pending", "待核单元"], [a => a.issues || "未见区间异常", "区间提示"],
        ], "section-check-table"));
      }
      if (offset) results.append(button("上一页", () => load(Math.max(0,offset-20))));
      if (last < r.matches) results.append(button("下一页", () => load(last)));
    } catch (error) {
      if (rev === revision) results.replaceChildren(notice(error.message));
    } finally {
      if (rev === revision) run.disabled = false;
    }
  };
  search.addEventListener("input", () => { revision++; results.replaceChildren(); run.disabled = false; });
  bar.addEventListener("submit", e => { e.preventDefault(); load(); });
  return details("整版核查与施工段汇总", el("p", "只读检查已存明细。筛选只影响下方施工段表，全版统计保持不变。", "muted"), bar, results);
}


export function renderLibraryHistory(list, pid, api) {
  const root = `/projects/${encodeURIComponent(pid)}/libraries`;
  let revision = 0;
  async function refresh(message) {
    const rev = ++revision;
    list.replaceChildren(el("p", "正在读取项目库版本…"));
    try {
      const {libraries, historical_libraries: historical = [], evidence_review: flagged = []} = await api.libraries(pid);
      if (rev !== revision) return;
      list.replaceChildren();
      if (message) list.append(el("p", message, "notice"));
      if (flagged.length) list.append(notice("以下版本的规划证据缺失或不一致，暂不能续编或导出。请核对归档。"
        + flagged.map(key=>key.slice(-8)).join("、")));
      if (!libraries.length) list.append(el("p", "当前数据版本暂无可用的已存方案。可先试排，在结果底部确认保存。"));
      const items = [...libraries, ...historical];
      const label = item => `${item.origin + 1}${item.horizon > 1 ? "–" + (item.origin + item.horizon) : ""} 年 · ${fmt(item.scheduled_sections)} 段 · ${money(item.spend_yuan)} · ${item.id.slice(-8)}`;
      for (const item of items) {
        const row = el("section", null, "library-version");
        const base = `${root}/${encodeURIComponent(item.id)}`;
        const template = item.decision_version === "v4_1";
        row.append(el("strong", label(item)));
        if (item.forecast_release_version === "v3_6") row.append(forecastTrace(item));
        if (historical.includes(item)) row.append(badge(`历史数据 ${item.data_version.slice(0, 8)}`));
        const note = item.parent_library_id ? `基于 ${item.parent_library_id.slice(-8)} · ${item.locked_through_year ? "锁定至 " + item.locked_through_year + " 年" : "全新重编"}` : status(item.strategy);
        row.append(el("small", `${note || "养护方案"} · ${new Date(item.created_at).toLocaleString("zh-CN")}`, "muted"),
          libraryLink("导出 CSV 明细", `/api/v6${base}/export.csv`));
        if (template) row.append(libraryLink("导出 Excel 决策模板", `/api/v6${base}/export.xlsx`));
        if (template || numeric(item.total_budget_yuan) || item.annual_caps_yuan?.length) {
          const controls = planControls({...item, horizon_years: item.horizon});
          row.append(el("small", [`总预算上限 ${numeric(controls.total) ? amountWan(controls.total) :
            controls.total === null ? "未设总额" : "待核"}`,
            ...controls.annual.map(r => `${r.year} 年 ${numeric(r.cap) ? amountWan(r.cap) : r.missing}`)].join(" · "), "muted"));
        }
        if (template) {
          row.append(el("small", [
            `水泥路面单列 ${fmt(item.cement_isolated_units ?? "待核")}`, `特殊构造物 ${fmt(item.special_structure_units ?? "待核")}`,
            `质量隔离 ${fmt(item.quarantined_units ?? "待核")}`, `安全复核 ${fmt(item.safety_review_units ?? "待核")}`,
            item.include_ancillary_cost === true ? "附加费已计入" :
              item.include_ancillary_cost === false ? "附加费未计入" : "附加费口径待核",
          ].join(" · "), "muted"));
          row.append(sectionCheck(base, api));
          const others = items.filter(o => o.id !== item.id && o.decision_version === "v4_1");
          if (others.length) {
            const choose = el("select");
            choose.setAttribute("aria-label", "选择对照原版");
            for (const o of others) choose.append(new Option(label(o), o.id));
            if (others.some(o => o.id === item.parent_library_id)) choose.value = item.parent_library_id;
            const diff = el("div");
            let request = 0;
            choose.addEventListener("change", () => { request++; diff.replaceChildren(); });
            const compare = button("查看变更", async () => {
              const number = ++request;
              const path = `${root}/${encodeURIComponent(choose.value)}/changes/${encodeURIComponent(item.id)}`;
              diff.replaceChildren(el("p", "正在按路线、车道及桩号对照…"));
              try {
                const data = await api.revision(path);
                if (number !== request) return;
                diff.replaceChildren();
                changesView(diff, data, path);
              } catch (error) {
                if (number === request) diff.replaceChildren(notice(error.message));
              }
            });
            row.append(details("与其他版本逐段对照", el("p", "选择原版，查看本版相对它的变化。跨版本时请核对数据、范围和实施年份。", "muted"), choose, compare, diff));
          }
          if (item.roll_forward || (!historical.includes(item) && item.horizon > 1 && (item.policy_mode === "unified_milp" ||
              (item.policy_mode === "target_inversion" && item.assessment_rule)))) {
            row.append(revisionControls(item, base, api, refresh));
          }
        }
        list.append(row);
      }
    } catch (error) {
      if (rev === revision) list.replaceChildren(notice(error.message));
    }
  }
  return refresh;
}


function libraryActions(root, snapshot, art, api) {
  const { project_id: pid, session_id: sid } = snapshot.session || {};
  if (!sid) return;
  const m = metrics(art);
  const exportOnly = !pid;
  const dataVersion = art.artifact?.data_version ?? m.data_version;
  const parameterVersion = art.artifact?.parameter_version ?? m.parameter_version;
  const box = el("section", null, "action-card library-actions");
  box.append(el("h3", exportOnly ? "导出完整规划" : "人工确认落库与导出"));
  root.append(box);
  const link = (title, href) => {
    const a = el("a", title, "action-button secondary compact");
    a.href = href;
    a.download = "";
    return a;
  };
  const bar = el("div", null, "library-bar");
  const base = `/api/v6/sessions/${encodeURIComponent(sid)}/artifacts/${encodeURIComponent(art.artifact_id)}`;
  const exports = [link("导出预览 CSV", `${base}/export.csv`), link("导出决策模板 (.xlsx)", `${base}/export.xlsx`)];
  if (exportOnly) {
    bar.append(...exports);
    box.append(bar);
    return;
  }
  const savedLink = (title, id, extension = "csv") => link(title,
    `/api/v6/projects/${encodeURIComponent(pid)}/libraries/${encodeURIComponent(id)}/export.${extension}`);
  const list = el("div");
  const history = details("已存项目库版本", list);
  const refresh = renderLibraryHistory(list, pid, api);
  history.addEventListener("toggle", () => history.open && refresh());
  const message = el("div", null, "library-message");
  message.setAttribute("role", "status");
  const save = button("保存为项目库版本", async () => {
    if (save.disabled) return;
    save.disabled = true;
    message.replaceChildren(el("p", "正在核对规划条件与版本…"));
    try {
      const result = await api.libraries(pid, {
        session_id: sid, artifact_id: art.artifact_id,
        expected_data_version: dataVersion, expected_parameter_version: parameterVersion,
      });
      message.replaceChildren(el("code", `已保存 ${result.library_id}`), savedLink("导出已存 CSV", result.library_id));
      if (template) message.append(savedLink("导出已存 Excel", result.library_id, "xlsx"));
      if (history.open) await refresh();
    } catch (error) {
      save.disabled = error.status === 409 || error.status === 422;
      message.replaceChildren(notice(error.status === 409 ? "项目版本已更新，请新建会话重新试排。" : error.message));
    }
  }, "action-button");
  const template = m.decision_version === "v4_1";
  save.disabled = Boolean(snapshot.read_only || (!template && m.plan_level !== "L2") || !(m.scheduled_sections > 0) ||
    m.selected_available === false || m.is_counterfactual || m.execution_mode === "counterfactual" ||
    !dataVersion || !parameterVersion);
  if (save.disabled) message.append(el("p", snapshot.read_only ? "历史版本仅供查阅。" :
    "仅可保存已绑定项目版本、含拟安排施工段的有效方案。"));
  if (template) box.append(el("p", "保存为试编方案。L1 初筛、预填等级和安全待核项仍须由工程师复核。", "muted"));
  bar.append(save, ...exports);
  box.append(bar, message, history);
}

function renderPlan(root, snapshot, api) {
  const current = turnArtifacts(selectedTurn(snapshot));
  const planItems = current.filter((r) => ["plan", "scenario_plan"].includes(r.artifact_kind));
  const plans = focusedFirst(planItems, preferredPlan(planItems));
  const comparison = findArtifact(snapshot, "comparison");
  const focus = snapshot.focusArtifactId;
  const compareFirst = comparison && focus === comparison.artifact_id;
  root.append(heading("连续施工方案与情景比较", "网级候选、项目核验和施工设计分层展示。"));
  root.append(notice("参考单价≠结算价。方案排序须经工程复核。"));
  if (compareFirst) renderComparison(root, comparison, snapshot);
  if (!plans.length && !comparison) {
    return root.append(notice("本轮未产生可查阅的方案或情景差分。"));
  }
  for (const art of focusedFirst(plans, focus)) {
    const m = metrics(art);
    const rows = art.l2_preview || [];
    const scenarios = scenarioSummaries(art);
    let selectedArea = m.selected_area_m2 ?? m.scheduled_area_m2;
    if (selectedArea == null && rows.length && rows.length === m.scheduled_sections &&
        rows.length === art.l2_rows && rows.every((r) => numeric(r.area_m2))) {
      selectedArea = rows.reduce((sum, r) => sum + r.area_m2, 0);
    }
    const head = el("div", null, "section-head");
    head.append(el("h3", plans.length > 1 ? `方案 ${plans.indexOf(art) + 1} · ${art.artifact_id.slice(-6)}` : "方案概览"));
    head.append(badge(scenarios.length ? `${scenarios.length} 个情景` :
      ({L1:"网级初筛",L2:"项目级试排",L3:"施工设计核验"})[m.plan_level] || "等级待核"));
    root.append(head);
    if (m.decision_version === "v4") {
      root.append(el("h3", `D4 · ${m.horizon_years} 年动态 MILP`),
        el("p", `${m.solver_status} · gap ${percent(m.mip_gap)} · JTG 5110 全网 KPI ${kpiStatus(m.jtg5110_kpi_status)}`),
        el("p", `五年风险参照预算 ${money(m.risk_reference_budget_yuan)} · ${m.robust_policy} · EVPI ${money(m.evpi_yuan)}`, "muted"));
    }
    if (m.decision_version === "v4_1") {
      root.append(kpis([
        ["决策方式", status(m.policy_mode)], ["执行年限", `${m.horizon_years} 年`],
        ["有效预算", m.effective_budget_yuan == null ? "未设总额" : money(m.effective_budget_yuan)],
        ["名义支出", money(m.spend_yuan)], ["折现现值", money(m.present_value_yuan),
          numeric(m.discount_rate) ? "年折现率 " + fmt(m.discount_rate * 100, 4) + "%" : ""],
        ["评定单元", fmt(m.total_segments ?? art.l2_rows)], ["连续施工段", fmt(m.scheduled_sections)],
        ["拟养护单元", fmt(m.scheduled_units)],
      ]), planEvidence(m));
      if (m.applied_prices?.length) root.append(priceReview(art, m, api));
    } else if (scenarios.length) {
      renderScenarioCards(root, scenarios);
    } else {
      root.append(kpis([
        ["有效预算", money(m.effective_budget_yuan)], ["计划支出", money(m.spend_yuan)],
        ["安排区段", fmt(m.scheduled_sections)], ["入选面积", area(selectedArea)],
        ["执行年限", m.horizon_years == null ? "待核" : `${m.horizon_years} 年`], ["权重方案", m.weight_regime ?? "待核"],
      ]));
    }
    if (m.decision_version !== "v4_1") {
      root.append(el("p", [m.model, status(m.strategy), m.price_basis].filter(Boolean).join(" · "), "muted"));
    }
    for (const issue of art.issues || []) root.append(notice(issue.message));
    let source = root;
    if (art.artifact_kind === "plan") {
      const summary = el("section", null, "plan-summary");
      root.append(summary);
      if (m.yearly_panel?.length || m.horizon_years) renderPlanControls(summary, m);
      libraryActions(root, snapshot, art, api);
      if (api.templateView || m.yearly_panel?.length) renderTemplate(root, art, api, summary);
      if (m.decision_version === "v4_1") continue;
      if (api.templateView) {
        source = details("原方案年度汇总与施工段复核");
        root.append(source);
      }
      annualPlan(source, m);
    }
    paged(source, art, api, (host, page) => {
      host.append(el("h3", "连续施工段与 L2 核验缺口"));
      const columns = [
        [(r) => r.route_id ?? r.route, "路线"],
        [(r) => r.section_id ?? r.construction_section ?? r.section ?? r.segment_id, "区段"],
        [(r) => r.station_range ?? (r.start_m == null ? null : `${r.start_m}–${r.end_m} m`), "桩号范围"],
        [(r) => status(r.direction), "方向"], ["lane", "车道"],
        [(r) => fmt(r.length_m ?? (numeric(r.end_m) && numeric(r.start_m) ? r.end_m - r.start_m : null)), "长度 m"],
        [(r) => fmt(r.area_m2), "面积 m²"],
        [(r) => r.treatment_name ?? r.method, "措施"], [(r) => r.primary_treatment_id ?? r.method_id, "工法编码"],
        [(r) => money(r.total_cost_yuan ?? r.allocated_yuan ?? r.estimate_yuan), "费用"],
        [(r) => fmt(r.Bel_eff, 4), "Bel_eff"], ["backup_status", "备选状态"],
        [(r) => r.l2_missing?.length ? list(r.l2_missing) : r.review ?? r.pending ?? status(r.L2), "复核与缺口"],
      ];
      if (scenarios.length) columns.unshift([(r) => status(r.scenario), "情景"]);
      if (page.some((r) => r.demand_year != null)) columns.unshift(["demand_year", "首次需求年"]);
      if (page.some((r) => r.year != null)) {
        columns.splice(page.some((r) => r.demand_year != null) ? 1 : 0, 0,
          [(r) => r.demand_year != null && r.status !== "拟安排" ? null : r.year, "实施年份"]);
      }
      for (const [field, title] of [["priority_rank", "需求排序"], ["baseline_pci", "基期 PCI"],
        ["segment_id", "单元"], ["status", "状态"], ["L3", "施工核验"]]) {
        if (page.some((r) => r[field] != null)) columns.push([field, title]);
      }
      host.append(table(page, columns));
    }, { search: art.l2_rows > 15, scenarios: scenarios.map((m) => m.scenario) });
  }
  if (comparison && !compareFirst) renderComparison(root, comparison, snapshot);
}

function actionForm(box, request, submit, memory = false) {
  const form = el("form", null, "decision-form");
  const reviewer = el("input");
  reviewer.placeholder = "审核人";
  reviewer.setAttribute("aria-label", "审核人");
  reviewer.required = true;
  reviewer.maxLength = 120;
  reviewer.value = "本机复核人";
  const reason = el("input");
  reason.placeholder = "复核意见（可选）";
  reason.setAttribute("aria-label", "复核意见");
  reason.maxLength = 240;
  form.append(reviewer, reason);
  const needsInput = request.kind === "request_missing_inputs";
  let option;
  if (request.options?.length) {
    option = el("select");
    option.append(new Option("请选择确认项", ""));
    for (const value of request.options) option.append(new Option(value, value));
  } else if (needsInput) {
    option = el("input");
    option.placeholder = "填写缺失输入";
    option.maxLength = 160;
  }
  if (option) {
    option.setAttribute("aria-label", "补充输入或选择确认项");
    form.append(option);
  }
  const feedback = el("div", null, "form-error");
  const actions = el("div", null, "action-row");
  form.addEventListener("submit", (e) => e.preventDefault());
  async function decide(action) {
    if (!form.reportValidity()) return;
    const selected = option?.value.trim() || null;
    if (option && action !== "reject" && !selected) {
      feedback.textContent = "请先选择确认项或填写补充输入。";
      return;
    }
    const buttons = [...actions.children];
    buttons.forEach((b) => { b.disabled = true; });
    try {
      await submit(request.request_id || request.event_id, {
        action, reviewer: reviewer.value.trim(), reason: reason.value.trim(), option: selected,
      });
    } catch (error) {
      feedback.textContent = error.message;
      buttons.forEach((b) => { b.disabled = false; });
    }
  }
  actions.append(button(needsInput ? "提交补充" : memory || request.memory_event_id ?
    (request.kind === "engineering_note" ? "保留备注" : "确认试算条件") : "确认本项复核",
    () => decide(needsInput ? "input" : "approve"), "action-button"));
  actions.append(button("驳回", () => decide("reject")));
  form.append(actions, feedback);
  box.append(form);
}

function cancelButton(label, run) {
  const control = button(label, async () => {
    control.disabled = true;
    try {
      await run();
    } catch (error) {
      control.disabled = false;
      control.after(notice(error.message));
    }
  });
  return control;
}

export function memoryDescription(item) {
  const p = item.payload || {};
  const scope = item.scope_summary || {};
  const validity = item.valid_from_year || item.valid_until_year
    ? `有效期 ${item.valid_from_year ?? "不限"}–${item.valid_until_year ?? "不限"}` : "";
  const place = [scope.route, scope.section, status(scope.direction), scope.lane, scope.segment_id,
    scope.start_m != null || scope.end_m != null ? `${scope.start_m ?? "待核"}–${scope.end_m ?? "待核"} 米` : ""]
    .filter(Boolean).join(" · ");
  let content;
  if (item.kind === "annual_budget_cap" && numeric(p.budget_yuan) && Number.isInteger(p.fiscal_year) &&
      Number.isInteger(p.horizon_years)) {
    const label = p.horizon_years === 1 ? `${p.fiscal_year} 年资金上限` :
      `${p.fiscal_year}–${p.fiscal_year + p.horizon_years - 1} 年总预算上限`;
    content = `${label} ${amountWan(p.budget_yuan)}（${fmt(p.budget_yuan)} 元）`;
    if (Array.isArray(p.annual_caps_yuan)) {
      const caps = p.annual_caps_yuan.map((cap, i) =>
        `${p.fiscal_year + i} 年 ${numeric(cap) ? amountWan(cap) : "受总包约束"}`);
      content += ` · 分年上限 ${caps.join("、")}`;
    }
  } else if (item.kind === "custom_unit_price") {
    content = `${p.treatment_id}　${fmt(p.unit_price_yuan_m2)} 元/㎡ · ${unwrapUntrusted(p.price_basis)}`;
  } else if (item.kind === "performance_target") {
    content = `${gradeLabel(p.highway_grade)} · ${p.metric} 至少 ${fmt(p.min_score)} 分`;
  } else if (item.kind === "confirmed_field_definition" && p.field_name !== "highway_grade") {
    content = [p.field_name,p.canonical_meaning,p.unit,p.score_version].map(unwrapUntrusted).filter(Boolean).join(" · ");
  } else if (item.kind === "rejected_treatment") {
    content = [p.treatment_id,p.reason_code,p.reason].map(unwrapUntrusted).filter(Boolean).join(" · ");
  } else if ((item.kind === "confirmed_field_definition" && p.field_name === "highway_grade" &&
      p.unit === "grade" && p.score_version === "v1") ||
      (item.kind === "engineering_note" && p.topic === "highway_grade")) {
    content = `公路技术等级　${gradeLabel(p.canonical_meaning ?? p.note)}`;
  }
  return [place, content ?? unwrapUntrusted(p.note || item.payload || item.text), validity].filter(Boolean).join(" · ");
}

export function memoryGuidance(item) {
  if (item.planning_application) return item.planning_application;
  if (item.status && !["proposed", "confirmed"].includes(item.status)) return "";
  if (["engineering_note", "confirmed_field_definition", "annual_budget_cap"].includes(item.kind)) {
    return "确认仅登记本地记录。请在「项目参数与预算」核定等级或资金上限，再核对方案采用值。";
  }
  return "";
}

function renderGovernance(root, snapshot, api) {
  const memory = snapshot.memory;
  const pending = snapshot.hitl_requests.filter((r) => !snapshot.read_only && r.status === "pending" && r.current !== false);
  root.append(heading("人工确认与后台作业", "审核决定记录在本地。请按各条记录的适用范围核对方案采用值。"));
  if (pending.length) root.append(el("h3", `待确认 ${pending.length} 项`));
  for (const request of pending) {
    const box = el("article", null, "action-card");
    box.append(badge("待确认", "warn"), el("h3", request.question));
    const linked = memory.records.find((r) => r.event_id === request.memory_event_id);
    if (linked) {
      box.append(el("p", memoryDescription(linked)));
      if (memoryGuidance(linked)) box.append(el("p", memoryGuidance(linked), "muted"));
    }
    if (request.expires_at) box.append(el("small", `截止 ${new Date(request.expires_at * 1000).toLocaleString("zh-CN")}`, "muted"));
    actionForm(box, linked ? { ...request, kind: linked.kind } : request, api.decideHitl);
    root.append(box);
  }
  const history = snapshot.hitl_requests.filter((r) => !pending.includes(r));
  if (history.length) root.append(details(`确认记录 ${history.length} 条`, ...history.map((r) =>
    el("p", [r.question, r.current === false ? "历史版本" : status(r.status), r.reviewer === "local_host" ? "本机复核人" : r.reviewer, r.option, r.reason].filter(Boolean).join(" · ")))));
  if (snapshot.jobs.length) root.append(el("h3", "后台计算"));
  for (const job of snapshot.jobs) {
    const box = el("article", null, "result-card");
    box.append(el("h4", status(job.job_type)), el("p", `${status(job.status)}　${job.progress ?? 0}%`));
    const progress = el("progress");
    progress.max = 100;
    progress.value = job.progress ?? 0;
    box.append(progress);
    if (["queued", "running"].includes(job.status)) {
      box.append(cancelButton("取消作业", () => api.cancelJob(job.job_id)));
    }
    if (job.status === "completed" && job.artifact_id) {
      box.append(button("查看作业成果", () => api.openArtifact(job.turn, job.artifact_id)));
    }
    root.append(box);
  }
  const header = el("div", null, "section-head");
  header.append(el("h3", "项目记忆"), badge(memory.knowledge_version));
  root.append(header);
  for (const conflict of memory.conflicts) {
    root.append(notice(`已确认的工程前提存在冲突　${status(conflict.kind)} · ${list(conflict.event_ids)}`));
  }
  const newest = [...memory.records].reverse();
  const focus = findArtifact(snapshot, "project_memory");
  const eventId = focus?.artifact_id === snapshot.focusArtifactId ? focus?.l2_preview[0]?.event_id : null;
  for (const item of newest.sort((a, b) => Number(b.event_id === eventId) - Number(a.event_id === eventId))) {
    const box = el("article", null, "result-card");
    const eligible = item.status === "confirmed" && !snapshot.read_only && item.can_apply_default;
    const label = item.review_label || status(item.status);
    box.append(el("strong", status(item.kind)), badge(label, item.status === "proposed" ? "warn" : ""));
    if (eligible && api.prepareParameter) box.append(button("带入项目参数并核对", () => api.prepareParameter(item.event_id)));
    box.append(el("p", memoryDescription(item)));
    if (memoryGuidance(item)) box.append(el("p", memoryGuidance(item), "muted"));
    box.append(el("small", `${item.knowledge_version} · ${item.event_id}`, "source-line"));
    if (!snapshot.read_only && item.status === "proposed") {
      const linked = pending.find((r) => r.memory_event_id === item.event_id);
      if (linked) box.append(el("p", "请在上方关联确认卡中处理。", "muted"));
      else actionForm(box, item, api.decideMemory, true);
    }
    root.append(box);
  }
  if (!memory.records.length) root.append(el("p", "暂无项目记忆。", "muted"));
  const versions = memory.versions.filter((v) => v !== memory.knowledge_version);
  if (!snapshot.read_only && (versions.length || memory.records.length)) {
    const row = el("div", null, "action-row");
    const select = el("select");
    select.setAttribute("aria-label", "目标记忆版本");
    for (const version of versions.reverse()) select.append(new Option(version, version));
    if (!versions.length) select.append(new Option(memory.knowledge_version, memory.knowledge_version));
    row.append(select, cancelButton("回滚记忆版本", async () => {
      if (window.confirm(`确认将整个项目的记忆回滚至 ${select.value}？此次操作将生成新版本。`)) {
        await api.rollbackMemory(select.value);
      }
    }));
    root.append(row);
  }
}

export function matchSpanReceipts(spans, receipts) {
  // Reserve exact references first, even when an unbound span finishes earlier.
  const remaining = new Set(receipts.filter((r) => !r.background));
  const matches = spans.map(() => null);
  for (const exact of [true, false]) {
    spans.forEach((step, index) => {
      const { artifact_id: id, role, tool_name: name } = step.attributes || {};
      if (role || Boolean(id) !== exact || (!id && !name)) return;
      const candidates = [...remaining];
      const receipt = id
        ? candidates.find((r) => r.artifact_id === id && r.tool_name === name)
          || candidates.find((r) => r.artifact_id === id)
        : candidates.find((r) => r.tool_name === name);
      if (receipt) {
        matches[index] = receipt;
        remaining.delete(receipt);
      }
    });
  }
  return matches;
}

function renderTrace(root, snapshot, api) {
  const turn = selectedTurn(snapshot);
  if (!turn) return;
  const telemetry = turn.telemetry || {};
  root.append(heading(`第 ${turn.turn} 轮审校与执行轨迹`, "以下步骤按本轮记录排列，展开可查看工具参数摘要和用量。"));
  const spans = turn.trace_steps || [];
  const usage = spans.filter((s) => s.usage).map((s) => s.usage);
  const tokens = usage.filter((u) => numeric(u.total_tokens));
  const total = tokens.reduce((n, u) => n + u.total_tokens, 0);
  root.append(kpis([
    ["本轮耗时", numeric(telemetry.latency_ms) ? `${fmt(telemetry.latency_ms, 0)} ms` : "未记录"],
    [tokens.some((u) => u.estimated) ? "估算令牌" : "总令牌", tokens.length ? fmt(total) : "未记录"],
    ["工具调用", fmt(spans.filter((s) => s.run_type === "tool").length)],
  ]));
  if (turn.loaded_skills.length) {
    root.append(el("h3", "本轮技能"));
    const strip = el("div", null, "level-strip");
    for (const skill of turn.loaded_skills) strip.append(badge(skill));
    root.append(strip);
  }
  const reports = focusedFirst(turn.subagent_reports.map((r) => ({ ...r, artifact_id: r.report_artifact_id })),
    snapshot.focusArtifactId);
  for (const report of reports) {
    const verdict = report.review_verdict;
    const box = el("article", null, "result-card");
    box.append(el("h3", status(report.role)), badge(verdict?.verdict || status(report.status),
      verdict && verdict.verdict !== "pass" ? "warn" : ""));
    if (verdict?.same_family_warning) box.append(el("p", "审校与协调模型同源，仍需人工复核。", "muted"));
    for (const finding of verdict?.findings || report.findings || []) {
      box.append(notice(finding.message || finding.description || unwrapUntrusted(finding)));
    }
    if (report.missing_evidence?.length) box.append(notice(`待补证据　${list(report.missing_evidence)}`));
    if (report.verified_facts?.length) {
      box.append(el("h4", "已核验事实"), table(report.verified_facts, [
        ["artifact_id", "成果"], ["knowledge_kind", "证据类型"], ["qualifier", "限定"], ["row_count", "行数"],
      ]));
    }
    if (["running", "queued", "pending"].includes(report.status)) {
      box.append(cancelButton("取消委托", () => api.cancelSubagent(report.subagent_id)));
    }
    root.append(box);
  }
  if (turn.warnings?.length) root.append(details("交付提示", ...turn.warnings.map((w) => el("p", status(w)))));
  const titles = {
    "agent_v6.preflight": "输入检查", "agent_v6.llm_call": "模型调用", "agent_v6.tool_call": "工具调用",
    "agent_v6.delivery_gate": "交付核验",
  };
  const timeline = el("ol", null, "timeline");
  const matches = matchSpanReceipts(spans, turn.receipts);
  for (const [index, step] of spans.entries()) {
    const name = step.attributes?.tool_name;
    const li = el("li");
    const title = [titles[step.name] || step.name, name, status(step.attributes?.role),
      numeric(step.latency_ms) ? `${fmt(step.latency_ms, 0)} ms` : ""].filter(Boolean).join(" · ");
    const payload = { ...step };
    const r = matches[index];
    if (r) {
      payload.receipt = { artifact_id: r.artifact_id, status: r.status, summary: r.summary,
        metrics: r.metrics, issues: r.issues, error: r.error };
    }
    li.append(details(title, el("pre", JSON.stringify(payload, null, 2))));
    timeline.append(li);
  }
  if (timeline.children.length) root.append(el("h3", "执行时间线"), timeline);
  else root.append(notice("本轮没有可用的步骤遥测。"));
}

const renderers = {
  inventory_measured: renderInventory,
  normative_docs: renderNormative,
  historical_cases: renderCases,
  screening_voi: renderScreening,
  forecast: renderForecast,
  plan_compare: renderPlan,
  governance_ops: renderGovernance,
  review_trace: renderTrace,
};

export function renderPanel(root, panelId, snapshot, api) {
  root.replaceChildren();
  root.scrollTop = 0;
  if (!snapshot.panels.includes(panelId)) return;
  const turn = selectedTurn(snapshot);
  if (!turn) return;
  const matching = turnArtifacts(turn).filter((r) => r.panel_id === panelId);
  if (turn.delivery_status === "incomplete") {
    root.append(notice(turn.answer?.split("\n", 1)[0] || turn.failure_reason || "还有部分内容未核实，请查看对话中的说明。"));
  }
  for (const receipt of matching) {
    const label = sourceLabel(turn, receipt);
    if (label) root.append(notice(`${artifactLabels[receipt.artifact_kind] || receipt.artifact_kind} · ${label} · ${receipt.artifact_id}`));
  }
  if (matching.length > 1) {
    const picker = el("div", null, "artifact-picker");
    for (const r of matching) {
      const control = button(`${artifactTitle(r)} · ${r.artifact_id.slice(-6)}`,
        () => api.openArtifact(snapshot.selected_turn, r.artifact_id), "artifact-chip");
      control.setAttribute("aria-pressed", String(r.artifact_id === (snapshot.focusArtifactId || preferredPlan(matching))));
      picker.append(control);
    }
    root.append(picker);
  }
  renderers[panelId](root, snapshot, api);
}
