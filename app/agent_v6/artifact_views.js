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
  engineering_note: "工程备注", delivery_reviewer: "交付审校", evidence_auditor: "证据核查",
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
  L0_seed_frozen: "L0 冻结快照",
  L1_cold_start: "L1 冷启动",
  L2_two_year_local: "L2 本地双年",
  L3_multi_year_adaptive: "L3 多年自适应",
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
function paged(root, artifact, api, draw, { search = true, sort = [], scenarios = [] } = {}) {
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
  if (search) controls.append(input, go);
  if (sort.length) controls.append(order);
  controls.append(prev, next, label);
  root.append(controls, host);
  function show(rows, total) {
    host.replaceChildren();
    prev.disabled = offset <= 0;
    next.disabled = offset + size >= total;
    const page = total ? Math.floor(offset / size) + 1 : 0;
    label.textContent = `第 ${page} / ${Math.ceil(total / size)} 页 · 共 ${fmt(total)} 行`;
    if (rows.length) draw(host, rows);
    else host.append(notice(query ? "没有匹配的记录，请调整搜索条件。" : "成果未返回明细。"));
  }
  async function loadPage(start) {
    const request = ++revision;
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
      const page = await api.artifactPage(artifact.artifact_id, params);
      if (request !== revision) return;
      offset = page.offset;
      show(page.rows, page.total);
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
    [(r) => [r.section, r.route].filter(Boolean).join(" / "), "路线"],
    ["year", "年份"], ["segment_id", "路段"],
    [(r) => r.value == null ? "—" : `${r.metric || ""} ${fmt(r.value)}`, "实测值"],
    [(r) => status(r.quality_blocked ? "quality_blocked_excluded" : r.state), "状态"],
    [trace, "原格核验"],
  ], "measured-table"));
}

export function groupedColumns(groupBy) {
  const labels = {
    route: "路线", section: "管理区段", direction: "方向", lane: "车道", year: "年份",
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

// One entry per segment and year. Missing scores are never coerced to zero.
export function forecastSeries(rows, metric = "PCI") {
  const key = metric.toLowerCase();
  const years = new Map();
  const individual = [];
  for (const row of rows) {
    const points = new Map();
    for (const p of Array.isArray(row.yearly) ? row.yearly : []) {
      if (!Number.isInteger(p?.year) || !numeric(p[key])) continue;
      points.set(p.year, p);
    }
    if (!points.size) continue;
    const series = [...points.values()].sort((a, b) => a.year - b.year);
    individual.push({ segment: row.segment_id, points: series });
    for (const p of series) {
      if (!years.has(p.year)) years.set(p.year, { sum: 0, n: 0, lower: [], upper: [] });
      const group = years.get(p.year);
      group.n += 1;
      group.sum += p[key];
      if (numeric(p[`${key}_min`]) && numeric(p[`${key}_max`]) && p[`${key}_min`] <= p[`${key}_max`]) {
        group.lower.push(p[`${key}_min`]);
        group.upper.push(p[`${key}_max`]);
      }
    }
  }
  const mean = [];
  const bounds = [];
  for (const year of [...years.keys()].sort((a, b) => a - b)) {
    const { sum, n, lower, upper } = years.get(year);
    mean.push({ year, [key]: sum / n, n });
    if (lower.length) bounds.push({ year, lower: Math.min(...lower), upper: Math.max(...upper) });
  }
  return { individual, mean, bounds };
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

function buildForecastChart({ individual, mean, bounds }, metric) {
  const key = metric.toLowerCase();
  const figure = el("figure", null, "forecast-figure");
  const svg = svgNode("svg", {
    viewBox: "0 0 580 268", class: "svg-chart", role: "img", "aria-label": `本页各年 ${metric} 预测均值与逐段曲线`,
  });
  const years = mean.map((p) => p.year);
  const start = years[0];
  const end = years.at(-1);
  const scores = individual.flatMap((r) => r.points.map((p) => p[key])).concat(bounds.flatMap((b) => [b.lower, b.upper]));
  const minimum = Math.floor(Math.min(...scores) / 5) * 5;
  const maximum = Math.ceil(Math.max(...scores) / 5) * 5;
  const low = Math.max(0, Math.min(minimum, maximum - 10));
  const high = Math.max(maximum, low + 10);
  const x = (year) => start === end ? 305 : 54 + 492 * (year - start) / (end - start);
  const y = (value) => 216 - 174 * (value - low) / (high - low);
  const path = (points, key, command = "M") => points.map((p, i) =>
    `${i ? "L" : command}${x(p.year).toFixed(2)} ${y(p[key]).toFixed(2)}`).join(" ");
  svg.append(svgNode("text", { x: 14, y: 21, class: "chart-axis-title" }, metric));
  for (let i = 0; i <= 4; i += 1) {
    const tick = low + i * (high - low) / 4;
    const grid = { x1: 54, x2: 546, y1: y(tick), y2: y(tick), stroke: i === 0 ? "#c5d9d1" : "#e2ece8" };
    if (i > 0) grid["stroke-dasharray"] = "3 4";
    svg.append(svgNode("line", grid));
    svg.append(svgNode("text", { x: 45, y: y(tick) + 4, "text-anchor": "end" }, fmt(tick)));
  }
  for (const year of years) {
    svg.append(svgNode("line", { x1: x(year), x2: x(year), y1: 216, y2: 221, stroke: "#c5d9d1" }));
    svg.append(svgNode("text", { x: x(year), y: 244, "text-anchor": "middle" }, year));
  }
  for (const group of contiguous(bounds)) {
    if (group.length === 1) {
      const p = group[0];
      svg.append(svgNode("line", { x1: x(p.year), x2: x(p.year), y1: y(p.lower), y2: y(p.upper),
        stroke: "#8cc8b4", "stroke-width": 7, "stroke-linecap": "round" }));
    } else {
      const d = `${path(group, "upper")} ${path([...group].reverse(), "lower", "L")} Z`;
      svg.append(svgNode("path", { d, fill: "#c6e7da", "fill-opacity": .58, class: "forecast-envelope" }));
    }
  }
  function plot(points, color, width, name, primary = false) {
    for (const group of contiguous(points)) {
      const line = svgNode("path", {
        d: path(group, key), fill: "none", stroke: color, "stroke-width": width,
        "stroke-linecap": "round", "stroke-linejoin": "round",
      });
      line.append(svgNode("title", {}, name));
      svg.append(line);
      for (const p of group) {
        const attrs = { cx: x(p.year), cy: y(p[key]), r: primary ? 4.4 : width + .7, fill: color };
        if (primary) {
          attrs.stroke = "#ffffff";
          attrs["stroke-width"] = 1.8;
        }
        const marker = svgNode("circle", attrs);
        marker.append(svgNode("title", {}, `${name}　${p.year} 年　${metric} ${fmt(p[key])}`));
        svg.append(marker);
      }
    }
  }
  const colors = ["#4d9682", "#cf8842", "#5a86b0", "#966fa1"];
  individual.slice(0, 4).forEach((series, i) => plot(series.points, colors[i], 1.6, series.segment || `路段 ${i + 1}`));
  plot(mean, "#055646", 3, "均值", true);
  const caption = el("figcaption", null, "chart-key");
  caption.append(el("strong", `本页 ${individual.length} 个可预测路段的逐年均值`));
  const legend = el("div", null, "chart-legend");
  legend.append(el("span", "逐年均值", "legend-item legend-mean"));
  legend.append(el("span", `前 ${Math.min(4, individual.length)} 段曲线`, "legend-item legend-sample"));
  if (bounds.length) legend.append(el("span", "上下界外包络", "legend-item legend-band"));
  caption.append(legend);
  figure.append(caption, svg, table(mean, [
    ["year", "预测年份"], ["n", "有效段数"], [(p) => fmt(p[key], 3), `平均 ${metric}`],
  ]));
  return figure;
}

function renderForecast(root, snapshot, api) {
  const artifact = findArtifact(snapshot, "forecast");
  const m = metrics(artifact);
  const metric = m.metric || "PCI";
  const key = metric.toLowerCase();
  const baseline = `baseline_${key}`;
  const title = m.horizon_years ? `${m.horizon_years} 年 ${metric} 预测` : `${metric} 预测`;
  root.append(heading(title, m.availability || "模型预测按起报年截断历史特征。"));
  if (!artifact) return root.append(notice("本轮没有预测成果。"));
  root.append(kpis([
    ["可预测路段", fmt(m.forecastable_segments), `共 ${fmt(m.total_segments)} 段`],
    ["预测值", fmt(m.valid_values)], ["缺少基期", fmt(m.missing_baseline_segments)],
  ]));
  const metaRow = el("div", null, "forecast-meta-row");
  metaRow.append(el("p", `起报年 ${m.as_of_year ?? "待核"}　模型 ${m.decay_model || m.model || "待核"}`, "muted"));
  if (m.traffic_scenarios === true) {
    metaRow.append(badge("含重车交通情景", "forecast-traffic-badge"));
  }
  root.append(metaRow);
  if (m.selected_model) {
    const universal = m.forecast_release_version === "v3_4";
    root.append(el("h3", `${universal ? "P3.4" : "P3.3"} · ${trackNames[m.selected_model] || m.selected_model}`),
      el("p", m.selection_rationale, "muted"));
    if (universal) {
      const tags = el("div", null, "forecast-meta-row");
      for (const value of [m.data_maturity_tier, m.feature_tier, m.calibration_mode, m.ood_warning_level]) {
        if (!value) continue;
        const tag = badge(Object.hasOwn(forecastLabels, value) ? forecastLabels[value] : value,
          value === m.ood_warning_level ? "warn" : "");
        tag.title = value;
        tags.append(tag);
      }
      if (typeof m.cache_hit === "boolean" && m.data_maturity_tier !== "L0_seed_frozen") {
        tags.append(badge(m.cache_hit ? "命中缓存" : "实时拟合"));
      }
      root.append(tags);
      const gap = m.year1_coupling_gap;
      if (numeric(gap?.mean_gap)) {
        const parts = [`首年耦合差（自然衰减 − 年度观测）${metric} ${fmt(gap.mean_gap, 3)} 分`];
        if (numeric(gap.mean_abs_gap)) parts.push(`平均绝对差 ${fmt(gap.mean_abs_gap, 3)} 分`);
        if (numeric(gap.n)) parts.push(`${fmt(gap.n, 0)} 个同址单元`);
        root.append(el("p", parts.join(" · "), "muted"));
      }
    }
    if (numeric(m.joint_any_exceed_prob)) {
      root.append(el("p", `Copula 联合超限概率均值 ${percent(m.joint_any_exceed_prob)} · ${fmt(m.joint_risk_segments)} 个有联合风险估计的路段`));
    }
  }
  const reasons = Object.entries(artifact.missing_reasons || {});
  if (reasons.length) {
    root.append(details("未预测路段的原因", ...reasons.map(([reason, count]) =>
      el("p", `${status(reason)}　${fmt(count)} 段`))));
  }
  paged(root, artifact, api, (host, rows) => {
    const series = forecastSeries(rows, metric);
    if (series.mean.length) host.append(buildForecastChart(series, metric));
    else host.append(notice(`本页无有效的逐年 ${metric} 数值，无法绘制曲线。请查看明细中的未算原因。`));
    const years = series.mean.map((p) => p.year);
    host.append(el("h3", `逐段年度 ${metric}`), table(rows, [
      ["route", "路线"], ["section", "管理区段"], [(r) => status(r.direction), "方向"], ["lane", "车道"],
      ["segment_id", "路段"], [(r) => fmt(r[baseline]), `基期 ${metric}`],
      ...years.map((year) => [(r) => fmt(r.yearly?.find((p) => p.year === year)?.[key]), String(year)]),
      ...(numeric(m.joint_any_exceed_prob) ? [[(r) => percent(r.yearly?.[0]?.joint_any_exceed_prob), "联合超限概率"]] : []),
      [(r) => status(r.reason), "未算原因"],
    ]));
  }, { sort: [[baseline, `基期 ${metric}`]] });
}

function focusedFirst(items, aid) {
  return [...items].sort((a, b) => Number(b.artifact_id === aid) - Number(a.artifact_id === aid));
}

function renderComparison(root, comparison, snapshot) {
  const references = turnArtifacts(selectedTurn(snapshot));
  const names = {
    spend_yuan: "支出（元）", scheduled_sections: "安排区段数", effective_budget_yuan: "有效预算（元）",
    horizon_years: "年限", demand_count: "需求数", valid_values: "预测值数", candidate_count: "候选数",
    requested_budget_yuan: "申请预算（元）", selected_area_m2: "入选面积（m²）",
  };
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
    if (row.parameter) root.append(el("p", `变化参数 ${row.parameter}　差值 ${fmt(row.delta_parameter)}`, "muted"));
    const changes = Object.entries(row.delta || {}).map(([key, delta]) => ({
      name: names[key] || key, base: fmt(metrics(a)[key]), other: fmt(metrics(b)[key]),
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

function templateOverview(view, m) {
  const board = el("div");
  const annual = "年度目标与资金控制看板";
  const reporting = "行政上报口径汇总表";
  const panel = view.yearly_panel || [];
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
    ["year", "年份"], ["rate_label", "优良 / 优等路率口径"],
    [(r) => templateRate(r.rate_pct), "实际路率"], [(r) => templateRate(r.target_rate_pct), "目标路率"],
    [attainment, "达标状态"], [(r) => templateBounds(r.rate_lo_pct, r.rate_hi_pct), "路率上下界 (%)"],
    [(r) => templateRate(r.coverage_pct), "评定覆盖率"],
    [(r) => fmt(r[meanKey]), `平均 ${metric}`], [(r) => fmt(r[`target_${meanKey}`]), `目标 ${metric}`],
    [(r) => templateBounds(r.mean_lo, r.mean_hi), `${metric} 上下界`],
    [(r) => numeric(r.trigger_pci) ? `PCI ≤ ${fmt(r.trigger_pci)}` : status(r.threshold_summary), "治理阈值"],
    [(r) => templateWan(r.cap_yuan), "年度上限 (万元)"],
    [(r) => templateWan(r.spend_yuan, r.spend_wan_yuan), "计划支出 (万元)"],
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
    [(r) => templateKm(r.total_km), "管养里程 (km)"], [(r) => templateKm(r.treated_km), "养护里程 (km)"],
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
    [(r) => r.route_id ?? r.route, "路线"], [(r) => [r.start_stake, r.end_stake].filter(Boolean).join("–"), "起讫桩号"],
    [(r) => status(r.direction), "方向"], ["lane", "车道"], ["highway_grade", "公路技术等级"],
    [(r) => fmt(r.length_m), "长度 (m)"], ["scheduled_year", "实施年份"],
    [(r) => r.safety_recheck == null ? "待核" : r.safety_recheck ? "需复核" : "未标记", "安全复核"],
    [templateVerification, "项目级核验与待补项"],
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

function renderTemplate(root, art, api) {
  const m = metrics(art);
  const title = "养护项目库逐年滚动明细";
  const section = el("section", null, "decision-template");
  const overview = el("div");
  const grid = el("div");
  const controls = el("div", null, "page-controls");
  const toggle = el("input");
  toggle.type = "checkbox";
  const filter = el("label", null, "decision-treated");
  filter.append(toggle, el("span", "仅看安排养护路段"));
  const year = el("select");
  year.setAttribute("aria-label", "按实施年份筛选");
  const route = el("input");
  route.type = "search";
  route.placeholder = "路线编号";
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
  section.append(overview, el("h3", title), controls, grid);
  root.append(section);

  function show(view, start) {
    if (!years) {
      years = view.yearly_panel?.length ? view.yearly_panel.map((r) => r.year) : view.years;
      year.append(new Option("全部实施年份", ""));
      for (const y of years) year.append(new Option(`${y} 年`, String(y)));
      overview.replaceChildren(templateOverview(view, m));
    }
    offset = start;
    const rows = view.unit_schedule;
    const total = view.total ?? rows.length;
    prev.disabled = start <= 0;
    next.disabled = start + size >= total;
    label.textContent = total ? `${start + 1}–${start + rows.length} / 共 ${fmt(total)} 段` : "共 0 段";
    grid.replaceChildren(rows.length ? templateSchedule(title, rows, years) : notice("没有符合筛选条件的路段。"));
  }

  function localPage(params) {
    const units = m.unit_schedule || art.l2_preview || [];
    const rows = units.filter((row) => (!params.treated_only || row.scheduled_year != null) &&
      (!params.year || row.scheduled_year === params.year) &&
      (!params.route || (row.route_id ?? row.route) === params.route));
    show({ ...m, total: rows.length, unit_schedule: rows.slice(params.offset, params.offset + size) }, params.offset);
    if (art.l2_rows > units.length) label.textContent += " · 仅显示本地预览";
  }

  async function load(start) {
    const request = ++revision;
    const params = { offset: Math.max(0, start), limit: size, treated_only: Boolean(toggle.checked) };
    if (year.value) params.year = Number(year.value);
    if (route.value.trim()) params.route = route.value.trim();
    prev.disabled = next.disabled = true;
    label.textContent = "正在读取方案…";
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

function libraryActions(root, snapshot, art, api) {
  const { project_id: pid, session_id: sid } = snapshot.session || {};
  if (!sid) return;
  const m = metrics(art);
  const exportOnly = !pid || m.decision_version === "v4_1";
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
  const savedLink = (title, id) => link(title,
    `/api/v6/projects/${encodeURIComponent(pid)}/libraries/${encodeURIComponent(id)}/export.csv`);
  const list = el("div");
  const history = details("已存项目库版本", list);
  let revision = 0;
  async function refresh() {
    const current = ++revision;
    list.replaceChildren(el("p", "正在读取版本…"));
    try {
      const { libraries, historical_libraries: historical = [] } = await api.libraries(pid);
      if (current !== revision) return;
      list.replaceChildren();
      if (!libraries.length) list.append(el("p", "当前数据版本暂无已存方案。"));
      for (const item of [...libraries, ...historical]) {
        const row = el("div", null, "library-version");
        const label = `${item.origin + 1}–${item.origin + item.horizon} · ${status(item.strategy)} · ${money(item.spend_yuan)}`;
        if (historical.includes(item)) row.append(badge(`历史数据 ${item.data_version.slice(0, 8)}`));
        row.append(el("span", label), savedLink("导出 CSV", item.id), el("code", item.id));
        list.append(row);
      }
    } catch (error) {
      if (current === revision) list.replaceChildren(notice(error.message));
    }
  }
  history.addEventListener("toggle", () => history.open && refresh());
  const message = el("div", null, "library-message");
  message.setAttribute("role", "status");
  const save = button("保存为项目库版本", async () => {
    if (save.disabled) return;
    save.disabled = true;
    message.replaceChildren(el("p", "正在核对预览并复算…"));
    try {
      const result = await api.libraries(pid, {
        session_id: sid, artifact_id: art.artifact_id,
        expected_data_version: m.data_version, expected_parameter_version: m.parameter_version,
      });
      message.replaceChildren(el("code", `已保存 ${result.library_id}`), savedLink("导出已存 CSV", result.library_id));
      if (history.open) await refresh();
    } catch (error) {
      save.disabled = error.status === 409 || error.status === 422;
      message.replaceChildren(notice(error.status === 409 ? "项目版本已更新，请新建会话重新试排。" : error.message));
    }
  }, "action-button");
  save.disabled = Boolean(snapshot.read_only || m.plan_level !== "L2" || !(m.scheduled_sections > 0) ||
    m.selected_available === false || m.is_counterfactual || m.execution_mode === "counterfactual" ||
    !m.data_version || !m.parameter_version);
  if (save.disabled) message.append(el("p", snapshot.read_only ? "历史版本仅供查阅。" : "仅可保存含拟安排施工段的 L2 项目预览。"));
  bar.append(save, ...exports);
  box.append(bar, message, history);
}

function renderPlan(root, snapshot, api) {
  const current = turnArtifacts(selectedTurn(snapshot));
  const plans = current.filter((r) => ["plan", "scenario_plan"].includes(r.artifact_kind));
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
    head.append(badge(scenarios.length ? `${scenarios.length} 个情景` : m.plan_level || "等级待核"));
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
        ["计划支出", money(m.spend_yuan)], ["安排区段", fmt(m.scheduled_sections)], ["拟养护单元", fmt(m.scheduled_units)],
      ]));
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
      libraryActions(root, snapshot, art, api);
      if (api.templateView || m.yearly_panel?.length) renderTemplate(root, art, api);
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
  reviewer.value = "local_host";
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
  actions.append(button(needsInput ? "提交补充" : memory ? "确认记忆" : "批准",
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

function renderGovernance(root, snapshot, api) {
  const memory = snapshot.memory;
  const pending = snapshot.hitl_requests.filter((r) => !snapshot.read_only && r.status === "pending" && r.current !== false);
  root.append(heading("人工确认与后台作业", "审核决定记录在本地，提交后立即更新项目状态。"));
  if (pending.length) root.append(el("h3", `待确认 ${pending.length} 项`));
  for (const request of pending) {
    const box = el("article", null, "action-card");
    box.append(badge("待确认", "warn"), el("h3", request.question));
    const linked = memory.records.find((r) => r.event_id === request.memory_event_id);
    if (linked) box.append(el("p", linked.payload?.note || linked.payload));
    if (request.expires_at) box.append(el("small", `截止 ${new Date(request.expires_at * 1000).toLocaleString("zh-CN")}`, "muted"));
    actionForm(box, request, api.decideHitl);
    root.append(box);
  }
  const history = snapshot.hitl_requests.filter((r) => !pending.includes(r));
  if (history.length) root.append(details(`确认记录 ${history.length} 条`, ...history.map((r) =>
    el("p", [r.question, r.current === false ? "历史版本" : status(r.status), r.reviewer, r.option, r.reason].filter(Boolean).join(" · ")))));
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
    box.append(el("strong", status(item.kind)), badge(status(item.status), item.status === "proposed" ? "warn" : ""));
    box.append(el("p", item.payload?.note || item.payload || item.text));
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
  if (turn.warnings.length) root.append(details("交付提示", ...turn.warnings.map((w) => el("p", w))));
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
      const control = button(`${artifactLabels[r.artifact_kind] || r.artifact_kind} · ${r.artifact_id.slice(-6)}`,
        () => api.openArtifact(snapshot.selected_turn, r.artifact_id), "artifact-chip");
      control.setAttribute("aria-pressed", String(r.artifact_id === snapshot.focusArtifactId));
      picker.append(control);
    }
    root.append(picker);
  }
  renderers[panelId](root, snapshot, api);
}
