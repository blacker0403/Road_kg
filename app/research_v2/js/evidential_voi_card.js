import { $, api, error, esc, number, pct, stake, yuan } from './api.js';
import { bindExport, svg, rect, text, ink, muted, green, blue, orange } from './svg_export.js';

const region = { NEG: '硬条件排除', POS_L1: '初筛通过', POS_FULL: '条件齐备',
  POS_PRETREAT: '需预处治', BND_ADVISORY: '建议偏离', BND_L1_MISSING: '初筛待核' };

export function screening(meta, methods) {
  let unit, rows, expanded = false, generation = 0, simulated = false;
  const packages = $('packages');
  for (const pkg of meta.test_packages) {
    const label = document.createElement('label');
    const input = document.createElement('input');
    input.type = 'checkbox'; input.value = pkg.package_id;
    label.title = pkg.method_ref + ' · ' + pkg.fields.join(' / ');
    label.append(input, document.createTextNode(pkg.label));
    packages.append(label);
  }
  const toggle = $('toggle-methods');
  const selected = () => Array.from(packages.querySelectorAll('input:checked'), x => x.value);
  function plot(all) {
    const sorted = rows.slice().sort((a, b) => (a.region === 'NEG') - (b.region === 'NEG') ||
      Number(b.l2_verified) - Number(a.l2_verified) || b.Bel_eff - a.Bel_eff);
    const shown = all ? sorted : sorted.slice(0, 5);
    let graph = text(0, 18, '工法', 12) + text(164, 18, 'Bel 硬支持 → Pl', 12)
      + text(349, 18, '建议符合度', 12) + text(546, 18, '判定', 12, muted, 'end');
    for (const [i, t] of shown.entries()) {
      const y = 42 + i * 35;
      const label = methods.get(t.treatment_id)?.label ?? t.treatment_id;
      const short = [...label].length > 14 ? [...label].slice(0, 13).join('') + '…' : label;
      graph += '<g><title>' + esc(label) + ' · ' + esc(t.region) + '</title>'
        + text(0, y+5, short, 13, ink, 'start', 550)
        + rect(164, y-4, 87, 9, '#e8eeeb', 3) + rect(164, y-4, 87*t.Pl_hard, 9, '#99c7b6', 3)
        + rect(164, y-4, 87*t.Bel_hard, 9, green, 3)
        + text(258, y+5, '[' + number(t.Bel_hard, 2) + ', ' + number(t.Pl_hard, 2) + ']', 12, ink)
        + rect(349, y-4, 48, 9, '#e8eeeb', 3) + rect(349, y-4, 48*t.S_adv, 9, blue, 3)
        + text(405, y+5, pct(t.S_adv, 0), 12, ink)
        + text(546, y+5, t.l2_verified ? 'L2 齐备' : region[t.region] ?? t.region, 12,
          t.region === 'NEG' ? '#864000' : '#075c4d', 'end', 550) + '</g>';
    }
    return svg(550, 30 + shown.length * 35, (simulated ? '反事实' : '原始') + '工法三层效力筛查', graph);
  }
  function draw() {
    $('evidence-chart').innerHTML = plot(expanded);
    toggle.textContent = expanded ? '收起' : '全部 ' + rows.length + ' 项 ↓';
    toggle.hidden = rows.length <= 5;
    toggle.setAttribute('aria-expanded', String(expanded));
    $('method-details').innerHTML = '<p>强制条件决定硬支持区间。条件性要求列明预处治，建议性要求单独计分。L1 为网级初筛，L2 为项目核验，L3 施工设计仍需现场复核。</p>'
      + rows.map(t => {
        const missing = t.l2_missing.join('、');
        const info = [t.obstacles.map(o => o.field).join('、'), t.pretreatment_codes.join('、'),
          missing ? 'L2 待核 ' + missing : '', t.advisory_deviations.map(d => '建议偏离 ' + d.field).join('、')];
        return `<p><b>${esc(methods.get(t.treatment_id)?.label ?? t.treatment_id)}</b> · ${esc(region[t.region] ?? t.region)}　${esc(info.filter(Boolean).join(' / '))}</p>`;
      }).join('');
  }
  async function simulate() {
    const request = ++generation;
    const ids = selected();
    if (!unit) return;
    $('sim-details').hidden = true;
    $('export-screening').disabled = Boolean(ids.length);
    if (!ids.length) {
      $('evidence-chart').removeAttribute('aria-busy');
      rows = unit.treatments; simulated = false;
      $('sim-result').textContent = '当前为原始证据 · 选择检测包查看 L2 核验与不确定度变化';
      draw(); return;
    }
    $('sim-result').textContent = '正在复核所选检测包…';
    $('evidence-chart').setAttribute('aria-busy', 'true');
    try {
      const result = await api('counterfactual_voi', {}, { segment_id: unit.segment_id,
        selected_packages: ids, assume_pass: $('assume-pass').checked });
      if (request !== generation) return;
      rows = result.treatments; simulated = true;
      const assumed = Object.entries(result.assumed_facts).map(([k, v]) => esc(k) + ' = ' + esc(v)).join('　');
      $('sim-inputs').innerHTML = '<p>' + (assumed || '没有可代入的缺失字段') + '</p>'
        + '<p>按检测包配置的通过概率，期望硬不确定度降幅为 ' + number(result.expected_gain.delta_U_hard, 3)
        + '，达到多方案核验目标的新增概率为 ' + pct(result.expected_gain.expected_dual_unlocks)
        + '。上方 ΣΔU 按本次假设直接计算。</p>';
      $('sim-details').hidden = false;
      $('sim-result').textContent = 'L2 齐备 ' + result.l2_before + ' → ' + result.l2_after + ' 项 · ΣΔU '
        + number(result.delta_U_hard, 3) + ' · 单独进场 ' + yuan(result.single_unit_cost_yuan)
        + (result.unresolved_fields.length ? ' · 缺情景值 ' + result.unresolved_fields.join('、') : '');
      draw(); $('export-screening').disabled = false;
    } catch (e) {
      if (request === generation) {
        rows = unit.treatments; simulated = false; draw();
        $('sim-result').textContent = '推演未完成，显示原始证据'; error(e);
      }
    } finally {
      if (request === generation) $('evidence-chart').removeAttribute('aria-busy');
    }
  }
  packages.onchange = $('assume-pass').onchange = simulate;
  toggle.onclick = () => { expanded = !expanded; draw(); };
  bindExport('export-screening', '工法证据与适用性', () => {
    const container = document.createElement('div'); container.innerHTML = plot(true);
    return container.firstElementChild;
  }, () => [unit.route_id, unit.direction, unit.lane, stake(unit.start_m), simulated
    ? '反事实补测推演 / 非实测入库 · ' + selected().join(' + ') + ($('assume-pass').checked ? ' 假设通过' : ' 假设未通过') : '原始筛查'].join(' · '));
  return data => {
    unit = data; expanded = false;
    packages.querySelectorAll('input').forEach(el => { el.checked = false; });
    $('assume-pass').checked = true;
    simulate();
  };
}
