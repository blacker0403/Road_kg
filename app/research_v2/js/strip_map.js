import { $, esc, gradeName, number, stake, gapName, yuan } from './api.js';
import { bindExport, svg, rect, text, line, dot, muted, ink, green, orange } from './svg_export.js';

const assetName = x => ({ bridge: '桥梁', tunnel: '隧道', subgrade: '路基', roadbed: '路基' })[x] ?? x ?? '未提供';
const warning = u => u.ood_warning_level && !['NORMAL', 'UNKNOWN'].includes(u.ood_warning_level);
const clamp = (x, lo, hi) => Math.max(lo, Math.min(x, hi));
const centre = u => (u.start_m + u.end_m) / 2;
const span = u => stake(u.start_m) + ' – ' + stake(u.end_m);
const viewportStake = m => stake(Math.round(m * 1000) / 1000);

// Both outputs use metre coordinates. Nothing is sampled from the bitmap on export.
function painter(ctx) {
  let xml = '';
  return {
    box(x, y, w, h, color, r = 0) {
      if (w <= 0) return;
      if (!ctx) { xml += rect(x, y, w, h, color, r); return; }
      ctx.fillStyle = color;
      ctx.beginPath(); ctx.roundRect(x, y, w, h, Math.min(r, w / 2, h / 2)); ctx.fill();
    },
    rule(x, y, x2, y2, color, size = 1, dash = '') {
      if (!ctx) { xml += line(x, y, x2, y2, color, size, dash); return; }
      ctx.strokeStyle = color; ctx.lineWidth = size; ctx.setLineDash(dash ? dash.split(' ').map(Number) : []);
      ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x2, y2); ctx.stroke();
    },
    label(x, y, value, size = 12, color = muted, anchor = 'start', weight = 500) {
      if (!ctx) { xml += text(x, y, value, size, color, anchor, weight); return; }
      ctx.fillStyle = color; ctx.textAlign = anchor === 'middle' ? 'center' : anchor;
      ctx.font = weight + ' ' + size + 'px -apple-system, "PingFang SC", sans-serif';
      ctx.fillText(value, x, y);
    },
    point(x, y, r, color) {
      if (!ctx) { xml += dot(x, y, r, color); return; }
      ctx.beginPath(); ctx.arc(x, y, r, 0, 2 * Math.PI); ctx.fillStyle = color; ctx.fill();
    },
    triangle(x, y, color) {
      if (!ctx) { xml += `<path d="M${x} ${y-6}l6 11h-12z" fill="${color}"/>`; return; }
      ctx.beginPath(); ctx.moveTo(x, y-6); ctx.lineTo(x+6, y+5); ctx.lineTo(x-6, y+5); ctx.fillStyle = color; ctx.fill();
    },
    vector: () => xml,
  };
}

export function stripMap(meta, methods, onSelect) {
  const canvas = $('strip'), tbody = $('unit-grid').tBodies[0];
  let data, current, lo, hi, left, right, width, drag, rowNodes, minSpan, legend;
  const total = () => data.end_m - data.start_m;
  const xAt = m => left + (m - lo) * (right - left) / (hi - lo);
  const metre = x => lo + (x - left) / (right - left) * (hi - lo);
  const overview = m => left + (m - data.start_m) / total() * (right - left);
  const overviewStake = x => data.start_m + (x - left) / (right - left) * total();
  const visible = u => u.start_m < hi && u.end_m > lo;
  const unitAt = x => data.units.findIndex(u => u.start_m <= metre(x) && u.end_m > metre(x));
  const method = id => methods.get(id)?.label ?? id ?? '—';

  function draw(vector = false) {
    if (!data) return;
    width = Math.max(290, Math.floor(canvas.getBoundingClientRect().width));
    left = width < 580 ? 75 : 122;
    right = width - (width < 580 ? 10 : 23);
    const ratio = window.devicePixelRatio || 1;
    let ctx = null;
    if (!vector) {
      canvas.width = Math.round(width * ratio); canvas.height = Math.round(268 * ratio);
      ctx = canvas.getContext('2d'); ctx.scale(ratio, ratio);
    }
    const g = painter(ctx);
    g.box(0, 0, width, 268, 'white');
    const rows = [[53, '物理构造'], [87, '安全复核'], [117, 'OOD 预警'], [151, 'v2 单元'], [188, 'v3 连片']];
    const pale = '#e9efec', axis = '#d6dfdb';
    const units = data.units.filter(visible);
    const clip = m => clamp(xAt(m), left, right);
    const active = data.units[current];
    const cx = xAt(centre(active));
    const cursorVisible = cx >= left && cx <= right;
    const cursor = clamp(cx, left + 39, right - 39);
    g.label(8, 23, '桩号 / m', 12);
    const stride = (hi - lo) / Math.max(2, Math.floor((right - left) / 100));
    const power = 10 ** Math.floor(Math.log10(stride));
    const step = [1, 2, 2.5, 5, 10].find(v => v * power >= stride) * power;
    for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) {
      const x = xAt(t);
      g.rule(x, 32, x, 211, axis, 1, '3 4');
      if (x < right - 25 && x > left + 9 && (!cursorVisible || Math.abs(x - cursor) > 82))
        g.label(x, 22, stake(t), 11, muted, 'middle');
    }
    for (const [y, label] of rows) {
      g.label(8, y + 4, label, width < 580 ? 11 : 13, ink, 'start', 600);
      g.box(left, y - 1, right - left, 2, pale);
    }
    const sections = new Map();
    for (const u of units) {
      const x = clip(u.start_m), w = clip(u.end_m) - x;
      // White gaps remain visible wherever the source has no observation.
      if (!data.structures.length) g.box(x, 42, w, 22, '#dce6e2');
      g.box(x, 143, Math.max(.5, w - .6), 16, pale);
      g.box(x, 176, Math.max(.5, w - .6), 24, pale);
      if (u.safety_recheck) g.triangle(x + w/2, 87, orange);
      if (warning(u)) g.box(x, 112, w, 10, '#984775');
      if (u.legacy_treatment_id) {
        g.box(x + .5, 143, Math.max(1, w - 1), 16, u.legacy_isolated_100m ? '#975000' : '#526e81', 1.6);
      }
      if (u.treatment_id) {
        const run = sections.get(u.section_id);
        sections.set(u.section_id, [run?.[0] ?? x, x + w]);
        g.box(x, 176, w + .15, 24, methods.get(u.treatment_id)?.color || green);
        if (u.is_transition) {
          for (let dx = -10; dx < w; dx += 5) {
            const start = Math.max(0, dx), end = Math.min(dx + 10, w);
            g.rule(x + start, 199 - (start-dx)*2.2, x + end, 199 - (end-dx)*2.2, 'white', 1.4);
          }
        }
      }
    }
    for (const [id, [x, end]] of sections) {
      g.rule(x, 175, x, 201, 'white', 1.3);
      if (end - x > 50 && width > 580) g.label((x+end)/2, 216, id, 11, muted, 'middle');
    }
    if (!units.some(warning) && width > 580 && units.length) {
      g.box(left + 2, 108, 105, 18, 'white');
      g.label(left + 7, 121, units.every(u => u.ood_warning_level === 'NORMAL') ? '当前范围无预警' : '未提供预警等级', 11);
    }
    const assets = data.structures.length ? data.structures : units;
    for (const s of assets.filter(visible)) {
      const code = s.special_kind || s.structure;
      const x = clip(s.start_m), w = clip(s.end_m) - x;
      if (!code) continue;
      if (['subgrade', 'roadbed'].includes(code)) {
        g.box(x, 42, w, 22, '#dce6e2');
        g.rule(x, 53, x + w, 53, 'white', 1.8, '8 6');
        continue;
      }
      const tunnel = code === 'tunnel';
      g.box(x, 42, w, 22, tunnel ? '#524963' : '#47675e', 2);
      if (w > 40) g.label(x + w/2, 57, assetName(code), 11, 'white', 'middle');
      else if (w > 7) g.rule(x + w/2, 47, x + w/2, 59, 'white', 1.5);
    }
    if (cursorVisible) {
      g.rule(cx, 29, cx, 211, '#064f42', 1.6);
      g.box(cursor-40, 4, 80, 25, '#075c4d', 5);
      g.label(cursor, 21, stake(active.start_m), 12, 'white', 'middle', 600);
      g.point(cx, 208, 4, '#075c4d');
    }
    g.label(8, 244, '全线索引', width < 580 ? 11 : 12);
    g.box(left, 229, right - left, 22, '#eef3f0', 4);
    for (const u of data.units) {
      const a = overview(u.start_m), b = overview(u.end_m);
      g.box(a, u.treatment_id ? 233 : 238, Math.max(1, b-a), u.treatment_id ? 14 : 4,
        u.treatment_id ? methods.get(u.treatment_id)?.color || green : '#99b1a9');
    }
    const a = overview(lo), b = overview(hi);
    g.box(a, 225, b - a, 2, green); g.box(a, 252, b - a, 2, green);
    for (const x of [a,b]) { g.box(x-3, 225, 6, 29, green, 2); g.box(x-.5, 235, 1, 9, 'white'); }
    if (vector) {
      let x = 8, y = 286;
      for (const [label, color] of legend) {
        const span = 34 + [...label].length * 12;
        if (x + span > width && x > 8) { x = 8; y += 23; }
        if (color) g.box(x, y-10, 14, 10, color, 1);
        else for (let i = 0; i < 3; i++) g.rule(x+i*4, y, x+i*4+5, y-10, muted, 1.5);
        g.label(x+20, y, label);
        x += span;
      }
      const owner = document.createElement('div');
      owner.innerHTML = svg(width, y+12, '线性路段图 ' + viewportStake(lo) + ' 至 ' + viewportStake(hi), g.vector());
      return owner.firstElementChild;
    }
    canvas.setAttribute('aria-label', '路段图 ' + viewportStake(lo) + ' 至 ' + viewportStake(hi) + '，当前 ' + span(active));
  }

  function setWindow(start, size) {
    const length = Math.min(total(), Math.max(minSpan * 3, size));
    lo = clamp(start, data.start_m, data.end_m - length); hi = lo + length;
    draw();
  }
  function zoom(factor, anchor = centre(data.units[current])) {
    if (anchor < lo || anchor > hi) anchor = (lo + hi) / 2;
    setWindow(anchor - (anchor - lo) * factor, (hi - lo) * factor);
  }
  function pick(index, focus = false, notify = true) {
    index = clamp(index, 0, data.units.length - 1);
    if (rowNodes[current]) {
      rowNodes[current].setAttribute('aria-selected', 'false'); rowNodes[current].tabIndex = -1;
    }
    current = index;
    const u = data.units[current], row = rowNodes[current];
    row.setAttribute('aria-selected', 'true'); row.tabIndex = 0;
    if (focus) row.focus({ preventScroll: true });
    if ($('unit-list').open) revealRow();
    if (centre(u) < lo || centre(u) > hi) setWindow(centre(u) - (hi-lo)/2, hi-lo);
    else draw();
    $('unit-stake').textContent = span(u);
    $('unit-tags').textContent = [gradeName(u.highway_grade), number(u.end_m-u.start_m, 1) + ' m',
      u.section_id ? u.section_id + ' · ' + method(u.treatment_id) : '本档未入选',
      u.is_transition ? '过渡单元' : '', u.pending ? '异常块待复测' : ''].filter(Boolean).join('　');
    if (notify) onSelect(u);
  }
  function revealRow() {
    const box = tbody.closest('.grid-scroll');
    box.scrollTop += rowNodes[current].getBoundingClientRect().top - box.getBoundingClientRect().top - 80;
  }
  $('unit-list').ontoggle = () => { if (data && $('unit-list').open) revealRow(); };
  function navigate(event) {
    if (!data) return;
    const move = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1, PageUp: -10, PageDown: 10 };
    const key = event.key;
    if (key in move) pick(current + move[key], event.currentTarget === tbody);
    else if (key === 'Home' || key === 'End') pick(key === 'Home' ? 0 : data.units.length-1, event.currentTarget === tbody);
    else if (key === '+' || key === '=') zoom(.6);
    else if (key === '-') zoom(1.6);
    else if (key === 'Enter' || key === ' ') pick(current, event.currentTarget === tbody);
    else return;
    event.preventDefault();
  }
  tbody.onkeydown = canvas.onkeydown = navigate;
  tbody.onclick = e => { const tr = e.target.closest('tr'); if (tr) pick(tr.sectionRowIndex, true); };
  $('zoom-in').onclick = () => data && zoom(.6);
  $('zoom-out').onclick = () => data && zoom(1.6);
  $('reset-zoom').onclick = () => data && setWindow(data.start_m, total());
  const local = e => e.clientX - canvas.getBoundingClientRect().left;
  const tip = $('strip-tip');
  canvas.onpointerdown = e => {
    if (!data || local(e) < left) return;
    canvas.setPointerCapture(e.pointerId);
    drag = { x: local(e), lo, overview: e.offsetY > 217, moved: false };
    tip.hidden = true;
  };
  canvas.onpointermove = e => {
    if (!data) return;
    const x = local(e);
    if (drag) {
      const dx = x - drag.x;
      drag.moved ||= Math.abs(dx) > 3;
      if (drag.moved) setWindow(drag.lo + dx / (right-left) * (drag.overview ? total() : lo-hi), hi-lo);
      return;
    }
    const u = data.units[unitAt(x)];
    tip.hidden = !u || x < left || x > right || e.offsetY > 214;
    if (!tip.hidden) {
      tip.textContent = span(u) + '\nPCI ' + number(u.pci_standard_t, 2) + ' · ' + (u.section_id || '本档未入选')
        + (u.treatment_id ? ' ' + method(u.treatment_id) : '') + (u.is_transition ? ' · 过渡' : '');
      tip.style.left = Math.max(0, Math.min(width - tip.offsetWidth, x + 10)) + 'px';
      tip.style.top = (e.offsetY > 120 ? e.offsetY - 62 : e.offsetY + 15) + 'px';
    }
  };
  canvas.onpointerup = e => {
    if (drag && !drag.moved) {
      const x = local(e);
      if (drag.overview) setWindow(overviewStake(x) - (hi-lo)/2, hi-lo);
      else if (unitAt(x) >= 0) pick(unitAt(x));
    }
    drag = null;
  };
  canvas.onpointerleave = () => { tip.hidden = true; };
  canvas.onpointercancel = () => { drag = null; };
  canvas.addEventListener('wheel', e => {
    if (!(e.ctrlKey || e.metaKey) || !data) return;
    e.preventDefault(); zoom(e.deltaY > 0 ? 1.2 : .8, metre(local(e)));
  }, { passive: false });
  new ResizeObserver(() => draw()).observe(canvas);
  bindExport('export-strip', '线性路段图', () => draw(true), () =>
    [data.route_id, data.direction, data.lane, viewportStake(lo) + ' – ' + viewportStake(hi), gapName(data.gap_mode),
      yuan(data.budget_yuan), '单路线限额 ' + number(100*data.route_cap) + '%',
      data.legacy_strategy ?? '本档无 v2 归档解',
      data.section_source === 'archive' ? 'v3 归档施工段' : 'R 编号按已选单元重建'].join(' · '));

  return (result, preferred) => {
    const same = data && ['route_id', 'direction', 'lane'].every(k => data[k] === result[k]);
    const previous = same ? data.units[current].segment_id : null;
    data = result;
    const units = data.units;
    minSpan = units.reduce((min, u) => Math.min(min, u.end_m-u.start_m), total());
    tbody.innerHTML = units.map(u => `<tr aria-selected="false" tabindex="-1">
      <td>${span(u)}</td><td>${esc(assetName(u.special_kind || u.structure))}</td><td>${number(u.pci_standard_t, 2)}</td>
      <td>${[u.safety_recheck ? '安全' : '', warning(u) ? 'OOD' : '', u.pending ? '待复测' : ''].filter(Boolean).join(' / ') || '—'}</td>
      <td>${esc(method(u.legacy_treatment_id))}${u.legacy_isolated_100m ? ' · 孤立' : ''}</td>
      <td>${esc(u.section_id)} ${esc(method(u.treatment_id))}${u.is_transition ? ' · 过渡' : ''}</td></tr>`).join('');
    rowNodes = tbody.rows;
    const activeMethods = new Set(units.map(u => u.treatment_id).filter(Boolean));
    const structures = new Set((data.structures.length ? data.structures : units).map(s => s.special_kind || s.structure));
    legend = [];
    if (structures.has('bridge')) legend.push(['桥梁', '#47675e']);
    if (structures.has('tunnel')) legend.push(['隧道', '#524963']);
    if (data.legacy_strategy) legend.push(['v2 已选', '#526e81'], ['孤立百米', '#975000']);
    for (const id of activeMethods) legend.push([method(id), methods.get(id)?.color || green]);
    if (units.some(u => u.is_transition)) legend.push(['过渡单元', null]);
    $('strip-legend').innerHTML = legend.map(([label, color]) => '<span>'
      + (color ? '<i class="swatch" style="background:' + esc(color) + '"></i>' : '<i class="swatch bridge"></i>')
      + esc(label) + '</span>').join('') + (data.legacy_strategy ? '' : '<span>本档无 v2 归档解</span>');
    $('list-caption').textContent = '路段明细 · ' + number(units.length) + ' 个单元　' + stake(data.start_m) + ' – ' + stake(data.end_m);
    const targets = units.filter(u => u.treatment_id && !u.is_transition);
    const pool = targets.length ? targets : units.filter(u => u.candidate);
    const target = pool[Math.floor(pool.length / 2)] ?? units[Math.floor(units.length / 2)];
    const ix = units.findIndex(u => u.segment_id === (preferred || previous));
    current = ix < 0 ? units.indexOf(target) : ix;
    if (!same || preferred) {
      const cells = Math.max(24, canvas.getBoundingClientRect().width / 6);
      const size = Math.min(total(), (units[current].end_m - units[current].start_m) * cells);
      lo = clamp(centre(units[current]) - size/2, data.start_m, data.end_m-size); hi = lo + size;
    }
    pick(current, false, previous !== units[current].segment_id);
  };
}
