import { $, api, error, options, number, pct, stake, directionName, gapName, yuan, esc } from './api.js';
import { bindExport, svg, rect, text, line, dot, ink, muted, blue, green, orange } from './svg_export.js';

const regimes = { W_ordinal: '有序权重', W_interval: '区间权重', W_uniform: '均匀权重' };
const scenarios = { 'Scenario-Full': '全样本', 'Scenario-Block-Clean': '隔离异常块' };
const factors = { cond: '技术状况', pred_risk: '预测风险', traffic: '交通量', age: '服役年限', evid: '证据支持' };
const color = p => {
  const t = Math.sqrt(p);
  return 'rgb(' + [237 - 230*t, 244 - 152*t, 241 - 164*t].map(Math.round).join(',') + ')';
};

export function ranking(meta, locate) {
  const labels = new Map(meta.routes.map(r => [r.route_id, r.label]));
  const label = r => [labels.get(r.route_id), directionName(r.direction) + ' ' + r.lane, stake(r.start_m)].join(' · ');
  options('rank-route', ['', ...labels.keys()], '', v => labels.get(v) ?? '全网');
  options('regime', meta.weight_regimes, meta.default_weight_regime, v => regimes[v] ?? v);
  options('scenario', meta.scenarios, meta.scenarios[0], v => scenarios[v] ?? v);
  let data, active;
  const basis = {
    archived_full: '归档全网名次，按期望名次排序',
    recomputed_block_clean: '移除异常块后使用原种子重算全网名次',
    filtered_full_ranks: '已隐藏待复测单元，列仍为原全网名次',
  };
  function draw() {
    const page = 12;
    const start = Math.floor(active / page) * page;
    const rows = data.rows.slice(start, start + page);
    const n = Number($('rank-range').value);
    const matrix = data.matrix.slice(start, start + page).map(r => r.slice(0, n));
    $('rank-summary').textContent = (rows.length ? (start+1) + '–' + (start+rows.length) : '0')
      + ' / ' + number(data.pool_count) + ' 个候选 · ' + number(n) + ' 个名次';
    if (!rows.length) {
      $('rank-chart').innerHTML = '<p class="note">当前范围没有可排序候选。</p>';
      $('rank-values').replaceChildren();
      return;
    }
    const row = data.rows[active];
    const max = matrix.reduce((m, row) => row.reduce((a, b) => Math.max(a,b), m), 0);
    const h = Math.max(326, rows.length * 25 + 85);
    const left = 210, size = 510 / n;
    let graph = text(2, 18, '路线 · 方向 / 车道 · 起点', 12)
      + text(left, 18, '名次 r', 12) + text(774, 18, '期望名次', 12, muted, 'end')
      + line(795, 8, 795, h-10);
    rows.forEach((u, i) => {
      const y = 32 + i * 25;
      const name = label(u);
      const short = name.length > 29 ? name.slice(0, 14) + '…' + name.slice(-13) : name;
      graph += `<g data-rank="${start+i}" style="cursor:pointer"><title>${esc(name)} · 前 ${u.top_k} 概率 ${pct(u.p_top_k)}</title>`
        + rect(0, y-2, 787, 24, start+i === active ? '#e1efe9' : 'white', 3)
        + text(3, y+13, short, 12, ink, 'start', start+i === active ? 650 : 400)
        + rect(left, y, 510, 20, color(0));
      matrix[i].forEach((v, j) => {
        if (v > 0) graph += `<rect x="${left+j*size}" y="${y}" width="${size+.03}" height="20" fill="${color(v/max)}"><title>${esc(name)} · 第 ${j+1} 名 · ${pct(v, 2)}</title></rect>`;
      });
      graph += text(773, y+14, number(u.expected_rank, 1), 13, ink, 'end') + '</g>';
    });
    const base = 33 + rows.length * 25;
    const ticks = new Set(Array.from({ length: 7 }, (_, i) => Math.round((n-1) * i/6)));
    for (const r of ticks) graph += text(left + (r+.5) * size, base+11, r+1, 11, muted, 'middle');
    for (let i = 0; i < 80; i++) graph += rect(left + i*1.8, base+24, 1.85, 8, color(i/79));
    graph += text(left-9, base+33, '0', 11, muted, 'end') + text(left+151, base+33, pct(max, 2), 11)
      + text(465, base+33, '色阶按概率平方根缩放 · 悬停查看单格概率', 11);
    const first = row.central_draws > 0;
    const weights = first ? row.central_weights : row.top_k_weights;
    graph += text(822, 21, first ? '第一名中心权重' : '前 ' + row.top_k + ' 名条件权重', 16, ink, 'start', 600)
      + text(822, 49, stake(row.start_m) + ' · 进入前 ' + row.top_k + ' 名概率 ' + pct(row.p_top_k), 13);
    if (!first) graph += text(822, 71, '第一名未命中，未估算第一名中心权重', 12, '#864000');
    Object.entries(weights).forEach(([k, v], i) => {
      const y = 96 + i*38;
      graph += text(822, y+5, factors[k] ?? k, 13, ink) + rect(903, y-5, 158, 11, '#e8eeeb', 3)
        + rect(903, y-5, v == null ? 0 : 158*v, 11, blue, 3) + text(1120, y+5, pct(v), 13, ink, 'end', 550);
    });
    graph += text(822, 297, '条件命中 ' + number(first ? row.central_draws : row.top_k_draws) + ' 次', 12);
    $('rank-chart').innerHTML = svg(1130, h, 'SMAA-2 名次可接受矩阵和条件中心权重', graph);
    $('rank-unit').value = String(active);
    $('rank-values').innerHTML = '<table><caption>' + esc(label(row)) + '</caption>'
      + '<thead><tr><th scope="col">名次 r</th><th scope="col">可接受概率 bᵢʳ</th></tr></thead><tbody>'
      + data.matrix[active].slice(0, n).map((p, j) => '<tr><td>' + (j+1) + '</td><td>' + pct(p, 2) + '</td></tr>').join('')
      + '</tbody></table>';
  }
  function choose(index) { active = index; draw(); }
  $('rank-unit').onchange = e => choose(Number(e.target.value));
  $('rank-range').onchange = draw;
  $('rank-chart').onclick = e => {
    const row = e.target.closest('[data-rank]');
    if (row) choose(Number(row.dataset.rank));
  };
  $('locate-rank').onclick = () => locate(data.rows[active]);
  async function refresh() {
    try {
      data = await api('smaa_matrix', { weight_regime: $('regime').value, scenario: $('scenario').value,
        route_id: $('rank-route').value, top_k: meta.ranking_count });
      const close = Math.min(meta.candidate_top_k, data.rank_count);
      options('rank-range', [...new Set([close, data.rank_count])], close, n =>
        n === data.rank_count ? '全部 ' + n + ' 名' : '前 ' + n + ' 名');
      $('rank-basis').textContent = basis[data.basis] + ' · 当前范围争议配对 ' + number(data.contested_pair_count) + ' 组';
      $('locate-rank').disabled = $('export-rank').disabled = $('rank-unit').disabled = !data.rows.length;
      options('rank-unit', data.rows.map((_, i) => i), 0, i => (i+1) + '　' + label(data.rows[i]));
      choose(0);
    } catch (e) { error(e); }
  }
  for (const id of ['regime', 'scenario', 'rank-route']) $(id).onchange = refresh;
  bindExport('export-rank', 'SMAA-2 名次可接受概率', 'rank-chart', () =>
    [data.weight_regime, data.scenario, basis[data.basis], $('rank-summary').textContent, label(data.rows[active])].join(' · '));
  return refresh;
}

function axes(left, title, xLabel, yLabel, xVals, yVals, exact = false) {
  const width = 452, height = 202, top = 61;
  const domain = values => {
    let lo = Math.min(...values), hi = Math.max(...values);
    const gap = Math.max((hi - lo) * .07, Math.abs(hi) * .002, .01);
    return [lo-gap, hi+gap];
  };
  const [x0, x1] = exact && xVals.length > 1 ? [xVals[0], xVals.at(-1)] : domain(xVals);
  const [y0, y1] = domain(yVals);
  const x = v => left + (v - x0)/(x1-x0)*width;
  const y = v => top + height - (v - y0)/(y1-y0)*height;
  let graph = text(left-54, 22, title, 16, ink, 'start', 600) + text(left-54, 46, yLabel, 12)
    + text(left+width/2, 311, xLabel, 12, muted, 'middle');
  for (let i = 0; i <= 4; i++) {
    const v = y0 + (y1-y0)*i/4, t = x0 + (x1-x0)*i/4;
    graph += line(left, y(v), left+width, y(v)) + text(left-9, y(v)+4, number(v, y1-y0 < 8 ? 2 : 0), 11, muted, 'end');
    if (!exact) graph += text(x(t), top+height+20, number(t, x1-x0 < 8 ? 2 : 0), 11, muted, 'middle');
  }
  if (exact) {
    let last = -Infinity;
    for (const t of xVals) {
      if (x(t)-last < 47 || (t !== xVals.at(-1) && x(xVals.at(-1))-x(t) < 47)) continue;
      graph += text(x(t), top+height+20, t, 11, muted, 'middle');
      last = x(t);
    }
  }
  return { graph, x, y };
}

function planGraph(plan, methods) {
  const f = plan.frontier, choose = plan.selected;
  const cost = f.map(r => r.budget_yuan / 10000), benefit = f.map(r => r.net_benefit_m2);
  const a = axes(62, '预算效益前沿', '已求解预算上限（万元）', '综合目标（等效 m²）', cost, benefit, true);
  let g = a.graph;
  for (const [i, point] of f.entries()) {
    const active = point.budget_yuan === plan.budget_yuan;
    if (i) g += line(a.x(cost[i-1]), a.y(benefit[i-1]), a.x(cost[i]), a.y(benefit[i]), '#72837c', 1.5, '3 4');
    if (active) g += dot(a.x(cost[i]), a.y(benefit[i]), 10, '#f4d6be');
    g += dot(a.x(cost[i]), a.y(benefit[i]), active ? 6 : 4.5, active ? orange : green,
      yuan(point.budget_yuan) + ' · 综合目标 ' + number(point.net_benefit_m2, 2));
  }
  const feasible = plan.epsilon.filter(r => r.feasible);
  if (feasible.length) {
    const b = axes(635, 'ε 约束三目标解集', '风险缓解（m²）', '性能面积增益（m²·年）', feasible.map(r => r.delta_risk_m2),
      feasible.map(r => r.delta_area_pqi_m2_yr));
    g += b.graph;
    const maxUrgency = Math.max(...feasible.map(p => p.evid_urgency_m2));
    for (const p of feasible.slice().sort((a, b) => Number(a.nondominated_on_grid) - Number(b.nondominated_on_grid))) {
      const r = maxUrgency > 0 ? 10 * Math.sqrt(p.evid_urgency_m2 / maxUrgency) : 3;
      g += dot(b.x(p.delta_risk_m2), b.y(p.delta_area_pqi_m2_yr), r, p.nondominated_on_grid ? blue : '#788781',
        '风险 ' + number(p.delta_risk_m2, 2) + ' · 性能 ' + number(p.delta_area_pqi_m2_yr, 2)
        + ' · 紧迫度 ' + number(p.evid_urgency_m2, 2));
    }
    g += text(581, 333, '圆面积 ∝ 证据紧迫度 · 蓝色为网格内非支配解 · 可行 ' + feasible.length + '/' + plan.epsilon.length, 12);
  } else {
    g += text(581, 22, 'ε 约束三目标解集', 16, ink, 'start', 600)
      + text(581, 64, plan.epsilon.length ? '该档无可行网格点' : '该约束组合未归档 ε 试算');
  }
  g += text(8, 333, '橙点为当前档位 · 虚线仅连接离散解', 12)
    + line(0, 355, 1130, 355) + text(8, 383, '工法组成', 15, ink, 'start', 600)
    + text(1120, 383, '按入选单元数计，含过渡单元 · n = ' + number(choose.n_units), 12, muted, 'end');
  let x = 8;
  const entries = Object.entries(plan.treatment_shares);
  entries.forEach(([id, value], i) => {
    const m = methods.get(id);
    const w = 1112 * value, lx = 8 + i%4 * 278, ly = 444 + Math.floor(i/4)*24;
    g += rect(x, 397, w, 20, m?.color ?? green)
      + rect(lx, ly-10, 12, 10, m?.color ?? green, 2)
      + text(lx+20, ly, (m?.label ?? id) + '  ' + pct(value), 13, ink);
    x += w;
  });
  return svg(1130, 439 + Math.ceil(entries.length / 4)*24, '预算前沿、三目标解集与工法组成', g);
}

export function portfolio(meta, methods, change) {
  let grid, plan;
  options('gap', meta.gap_modes, meta.default_gap_mode, gapName);
  const slider = $('budget');
  function updateGrid(preferred) {
    const mode = $('gap').value, nodes = meta.plan_nodes.filter(n => n.gap_mode === mode);
    const caps = meta.route_equity_caps.filter(c => nodes.some(n => n.route_cap === c));
    const cap = caps.includes(Number($('cap').value)) ? Number($('cap').value) : Math.max(...caps);
    options('cap', caps, cap, c => pct(c, 0));
    grid = meta.budget_grid_yuan.filter(b => nodes.some(n => n.route_cap === cap && n.budget_yuan === b));
    const budget = grid.includes(preferred) ? preferred : grid[Math.floor(grid.length/2)];
    options('quick-budget', grid, budget, yuan);
    slider.max = grid.length - 1; slider.value = grid.indexOf(budget);
    slider.disabled = grid.length < 2;
    $('budgets').innerHTML = grid.map((_, i) => `<option value="${i}"></option>`).join('');
    $('range-labels').innerHTML = grid.length > 1
      ? '<span>' + yuan(grid[0]) + '</span><span>' + grid.length + ' 档</span><span>' + yuan(grid.at(-1)) + '</span>'
      : '<span>该路线限额仅归档此档</span>';
    return read();
  }
  function read() {
    const value = grid[Number(slider.value)];
    $('quick-budget').value = String(value);
    $('budget-value').textContent = yuan(value);
    slider.setAttribute('aria-valuetext', yuan(value));
    return { budget_yuan: value, gap_mode: $('gap').value, route_cap: Number($('cap').value) };
  }
  $('cap').onchange = $('gap').onchange = () => change(updateGrid(Number($('quick-budget').value)));
  slider.oninput = () => change(read());
  $('quick-budget').onchange = e => { slider.value = grid.indexOf(Number(e.target.value)); change(read()); };
  bindExport('export-plan', '预算效益与工法组合', 'plan-chart', () =>
    yuan(plan.budget_yuan) + ' · ' + gapName(plan.gap_mode) + ' · 单路线占比上限 ' + pct(plan.route_cap) + ' · 参考价情景');
  function show(data) {
    plan = data;
    const p = plan.selected, eq = plan.equal_spend;
    $('spend').innerHTML = number(p.total_cost_yuan / 10000, 2) + '<small>万元</small>';
    $('sections').innerHTML = number(p.n_sections) + '<small>段</small>';
    $('length').innerHTML = number(p.awarded_length_m / 1000, 2) + '<small>km</small>';
    $('plan-chart').innerHTML = planGraph(plan, methods);
    const metrics = [['同约束 · 相对较优贪心', p.gain_vs_best_greedy_pct == null ? '未归档' : number(p.gain_vs_best_greedy_pct, 3) + '%'],
      ['等支出上限 · 增益', eq?.gain_at_greedy_spend_pct == null ? '未归档' : number(eq.gain_at_greedy_spend_pct, 3) + '%'],
      ['需求 / 过渡单元', number(p.n_candidates) + ' / ' + number(p.n_transitions)],
      ['全寿命费用现值', yuan(p.lcca_pvc_yuan)]];
    $('duel').innerHTML = metrics.map(([k,v]) => `<div>${esc(k)}<strong>${esc(v)}</strong></div>`).join('');
    $('comparison').hidden = !plan.matched_duel.length;
    const cases = eq ? [...plan.matched_duel, { ...eq, strategy: '等支出上限复算' }] : plan.matched_duel;
    $('strategy-table').innerHTML = '<table><thead><tr><th>策略</th><th>实际支出</th><th>施工段</th><th>安全覆盖</th><th>综合目标（等效 m²）</th></tr></thead><tbody>'
      + cases.map(r => `<tr><td>${esc(r.strategy)}</td><td>${yuan(r.total_cost_yuan)}</td><td>${number(r.n_sections)}</td><td>${number(r.safety_covered)}</td><td>${number(r.net_benefit_m2, 2)}</td></tr>`).join('') + '</tbody></table>';
    $('plan-note').textContent = '实际支出 ' + yuan(p.total_cost_yuan) + '，含进场费 ' + yuan(p.setup_yuan)
      + '。' + (eq ? '同约束对照采用相同安全承诺和施工长度下限。等支出复算将上限收紧至较优贪心的实际支出 '
        + yuan(eq.greedy_spend_yuan) + '，优化后支出 ' + yuan(eq.total_cost_yuan) + '。'
        : '当前约束组合未归档匹配对照。' + (plan.route_cap < 1
          ? '图中 R 编号按归档的入选清单和连续桩号重建。v2 为同档原方案，未加本项路线限额。' : ''));
  }
  return { initial: updateGrid(meta.default_budget_yuan), show };
}
