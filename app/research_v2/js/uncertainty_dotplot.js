import { $, esc, number, pct, stake } from './api.js';
import { bindExport, svg, rect, text, line, dot, ink, blue, green, orange, muted } from './svg_export.js';

function trajectory(points, y) {
  const series = points.filter(p => p.pci_stabilized_ipcw != null);
  if (!series.length) return text(0, y + 28, '未提供长期预测');
  const values = series.flatMap(p => [p.pci_min, p.pci_max, p.pci_stabilized_ipcw]).filter(v => v != null);
  const low = Math.min(...values), high = Math.max(...values);
  const year = i => series[i].target_year;
  const x = i => 34 + (year(i) - year(0)) * 485 / Math.max(1, year(series.length-1) - year(0));
  const sy = v => y + 72 - 33 * (v - low) / Math.max(.2, high - low);
  const continuous = series.every((p, i) => i === 0 || year(i) === year(i-1)+1);
  const scenario = series[0].scenario;
  const growth = { low: '低增长', medium: '中增长', high: '高增长', zero: '零增长' };
  let graph = text(0, y, '五年 PCI 轨迹', 15, ink, 'start', 600)
    + text(547, y, '稳定化 IPCW · ' + (growth[scenario] ?? scenario ?? '归档情景'), 12, muted, 'end');
  const coords = key => series.map((p, i) => x(i) + ',' + sy(p[key]));
  if (continuous && series.every(p => p.pci_min != null && p.pci_max != null)) {
    const poly = [...coords('pci_min'), ...coords('pci_max').reverse()].join(' ');
    graph += `<polygon points="${poly}" fill="#dbece6"/>`;
  }
  if (continuous) graph += `<polyline points="${coords('pci_stabilized_ipcw').join(' ')}" stroke="${green}" stroke-width="2.2" fill="none"/>`;
  series.forEach((p, i) => {
    const v = p.pci_stabilized_ipcw;
    graph += dot(x(i), sy(v), 4, green, p.target_year + ' · ' + number(v, 2))
      + text(x(i), sy(v) - 10, number(v, 2), 12, ink, 'middle', 550)
      + text(x(i), y + 97, p.target_year, 12, muted, 'middle');
  });
  return graph;
}

export function showPrediction(unit) {
  const p = unit.prediction;
  const names = [['PCI_standard', p.pci_standard], ['PQI', p.pqi]];
  const tau = p.tau_crit;
  const values = [tau, ...names.flatMap(([, v]) => v ? [...v.dots, v.lo, v.hi] : [])].filter(v => v != null);
  const min = Math.max(0, Math.floor(Math.min(...values) - 1));
  const max = Math.min(100, Math.ceil(Math.max(...values) + 1));
  const x = v => 20 + 505 * (v - min) / Math.max(max - min, 1);
  let body = '', y = 20;
  for (const [title, item] of names) {
    body += text(0, y, title, 16, ink, 'start', 650);
    if (!item) {
      body += text(547, y, title === 'PQI' && p.input_mode === 'pci_fallback'
        ? '仅有 PCI 预测，缺少合成分项' : '未提供预测分位数', 13, muted, 'end');
      y += 52;
      continue;
    }
    const interval = item.lo == null || item.hi == null ? '区间未提供' : '[' + number(item.lo, 2) + ', ' + number(item.hi, 2) + ']';
    body += text(547, y, '中位数 ' + number(item.median, 2) + '　CQR ' + interval, 14, ink, 'end', 550);
    const baseline = y + 73;
    if (item.lo != null && item.hi != null) {
      body += rect(x(item.lo), y+13, Math.max(1, x(item.hi)-x(item.lo)), 60, '#e7f2ed', 3)
        + line(x(item.lo), baseline, x(item.hi), baseline, green, 2);
    }
    if (tau != null) body += line(x(tau), y+9, x(tau), baseline+4, orange, 1.6, '4 3');
    // Pack equal-probability dots vertically. Preserve the exact horizontal quantile positions.
    const levels = [];
    const dots = item.dots.map(v => {
      let level = 0;
      while (levels[level] != null && x(v) - levels[level] < 11) level++;
      levels[level] = x(v);
      return [v, level];
    });
    const pitch = Math.min(11, 57 / Math.max(1, levels.length));
    for (const [v, level] of dots) {
      body += dot(x(v), baseline - pitch*(level+.5)-2, Math.min(4.5, pitch*.43),
        tau != null && v < tau ? orange : blue, '5% · ' + number(v, 2));
    }
    const step = Math.max(1, Math.ceil((max-min) / 6));
    for (let t = min; t <= max; t += step) {
      body += line(x(t), baseline+3, x(t), baseline+8, muted) + text(x(t), baseline+24, t, 12, muted, 'middle');
    }
    y += 130;
  }
  body += line(0, y-11, 550, y-11) + trajectory(p.trajectory, y+16);
  const risk = p.ood_warning_level;
  $('ood').textContent = risk === 'NORMAL' ? 'OOD 正常' : 'OOD ' + (risk && risk !== 'UNKNOWN' ? '预警' : '未提供');
  $('ood').title = [risk, '历史支持 ' + number(p.route_mode_hist_support)].join(' · ');
  $('ood').classList.toggle('warn', risk !== 'NORMAL');
  $('forecast-legend').innerHTML = '<span><i class="swatch point"></i>每点 5%</span>'
    + '<span><i class="swatch interval"></i>分块 CQR 区间</span>'
    + (tau == null ? '' : '<span><i class="swatch critical"></i>临界值 τ = ' + number(tau, 1) + '</span>');
  const summary = names.map(([k, v]) => v
    ? k + ' 中位数 ' + number(v.median, 2) + '，CQR ' + number(v.lo, 2) + ' 至 ' + number(v.hi, 2)
    : k + ' 缺测').join('。');
  $('forecast-chart').innerHTML = svg(550, y + 124, p.target_year + ' 年分位点预测与五年 PCI 轨迹。' + summary, body);
  $('forecast-note').textContent = [p.as_of_year + ' → ' + p.target_year,
    p.pci_standard?.probability != null ? 'PCI 低于临界值的概率 ' + pct(p.pci_standard.probability) : '',
    p.pqi ? 'PQI · ' + (p.pqi_copula ?? '归档') + ' Copula' : 'PCI 单指标模式',
    risk !== 'NORMAL' ? '历史路线模式支持 ' + number(p.route_mode_hist_support) : ''].filter(Boolean).join('　');
  $('coverage').innerHTML = '<p>依 Fernandes 等（CHI 2018）的分位点图表示等概率质量。20 个中点在归档分位数间线性插值，超出两端时取端点。点数仅用于读图，风险值来自模型分布。五年阴影表示不同删失修正方法的包络。</p>'
    + p.trajectory.map(v => '<p>' + esc(v.target_year) + ' 年 · IPCW ' + number(v.pci_stabilized_ipcw, 2)
      + (v.pci_min == null || v.pci_max == null ? '' : '　包络 [' + number(v.pci_min, 2) + ', ' + number(v.pci_max, 2) + ']') + '</p>').join('')
    + p.coverage.map(c => `<p>${esc(c.model)} · ${esc(c.indicator)} · ${esc(c.stratum)}　${esc(c.as_of_year)} 起报历史覆盖 ${pct(c.coverage)}（n = ${number(c.n)}）</p>`).join('');
  bindExport('export-forecast', '性能预测与长期轨迹', 'forecast-chart', () =>
    `${unit.route_id} ${unit.direction} ${unit.lane} ${stake(unit.start_m)} · ${p.target_year} 年 · 各点 5% · 绿色带为分块 CQR，虚线为临界值 ${tau ?? '未提供'} · ${risk}`);
}
