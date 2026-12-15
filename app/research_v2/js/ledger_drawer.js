import { $, api, esc, number, stake, yuan, gapName, gradeName } from './api.js';

const factNames = { pci_standard: 'PCI_standard', pci: 'PCI_standard', rqi: 'RQI', pqi: 'PQI', sri: 'SRI',
  rdi: 'RDI', pbi: 'PBI', pwi: 'PWI', pssi: 'PSSI' };
const quote = (source, value) => `<code>${esc(source)}</code><pre>${esc(value)}</pre>`;
const facts = data => Object.entries(data).map(([k, v]) =>
  `<span>${esc(factNames[k] ?? k)}　<b>${esc(v)}</b></span>`).join('');

export function ledgerDrawer(meta, methods) {
  const dialog = $('drawer'), body = $('drawer-body'), close = $('close-drawer');
  let opener, version = 0;
  function open(title, trigger) {
    opener = $(trigger);
    $('drawer-title').textContent = title; body.replaceChildren();
    dialog.showModal(); dialog.scrollTop = 0; close.focus();
    return ++version;
  }
  close.onclick = () => dialog.close();
  dialog.addEventListener('close', () => { version++; opener?.focus({ preventScroll: true }); });
  dialog.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.preventDefault(); dialog.close(); return; }
    if (e.key !== 'Tab') return;
    const focusable = [...dialog.querySelectorAll('button:not(:disabled), a[href], select:not(:disabled), summary, [tabindex="0"]')]
      .filter(el => !el.hidden && !el.closest('[hidden]'));
    const first = focusable[0], last = focusable.at(-1);
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });

  $('open-ledgers').onclick = async () => {
    const serial = open('工程台账', 'open-ledgers');
    try {
      const ledgers = await api('ledgers');
      if (serial !== version) return;
      body.innerHTML = '<p class="note">Phase C 归档方案 · ' + esc(yuan(meta.ledger_budget_yuan))
        + ' · ' + esc(gapName(meta.ledger_gap_mode)) + '。台账固定为归档版本，不随页面试选变化。</p>'
        + ledgers.map(l => `<div class="ledger-row">
          <button data-ledger="${esc(l.ledger_id)}" aria-pressed="false">${esc(l.ledger_id)}　${esc(l.label)}<small>${number(l.row_count)} 行</small></button>
          <a class="download" download href="${esc(l.download_url)}" aria-label="下载${esc(l.label)}"><svg><use href="#download"/></svg>${esc(l.filename.split('.').at(-1).toUpperCase())}</a></div>`).join('')
        + '<div id="preview" aria-live="polite"></div>';
      const buttons = [...body.querySelectorAll('[data-ledger]')];
      async function preview(item, offset = 0, sheet, focus = '') {
        try {
          const page = await api('ledgers/' + encodeURIComponent(item.ledger_id),
            { limit: 10, offset, sheet }, null, 'ledger-page');
          if (version !== serial) return;
          buttons.forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.ledger === item.ledger_id)));
          const end = offset + page.rows.length;
          $('preview').innerHTML = `<h3>${esc(item.label)}</h3><div class="pager">
            <span>${page.total ? offset+1 : 0}–${end} / ${page.total}</span>
            ${Object.keys(item.sheets).length > 1 ? '<select aria-label="工作表" id="sheet">' +
              Object.keys(item.sheets).map(s => `<option ${s === page.sheet ? 'selected' : ''}>${esc(s)}</option>`).join('') + '</select>' : ''}
            <button id="prev-page" ${offset ? '' : 'disabled'}>上一页</button>
            <button id="next-page" ${end >= page.total ? 'disabled' : ''}>下一页</button></div>
            <div class="scroll" tabindex="0" role="region" aria-label="台账数据"><table aria-label="${esc(item.label)}">
            <thead><tr>${page.columns.map(k => '<th>' + esc(k) + '</th>').join('')}</tr></thead>
            <tbody>${page.rows.map(r => '<tr>' + page.columns.map(k => '<td>' + esc(r[k]) + '</td>').join('') + '</tr>').join('')}</tbody></table></div>`;
          if ($('sheet')) $('sheet').onchange = e => preview(item, 0, e.target.value, 'sheet');
          $('prev-page').onclick = () => preview(item, Math.max(0, offset-page.limit), page.sheet, 'prev-page');
          $('next-page').onclick = () => preview(item, end, page.sheet, 'next-page');
          if (focus) ($(focus).disabled ? $('preview').querySelector('button:enabled') : $(focus))?.focus();
        } catch (e) {
          if (serial === version && e.name !== 'AbortError') $('preview').textContent = e.message;
        }
      }
      buttons.forEach((b, i) => { b.onclick = () => preview(ledgers[i]); });
      await preview(ledgers[0]);
    } catch (e) { if (serial === version) body.textContent = e.message; }
  };

  return unit => {
    open('单元证据链', 'open-evidence');
    const d = unit.provenance;
    const queue = { preventive_candidate: '预防性养护候选', rehab_review_queue: '修复养护复核',
      fallback_low_pci_inspection_queue: '单指标低分补检', routine_monitoring: '常规监测' }[unit.maintenance_triage];
    const role = { full_5_decision_grade: '五项指标决策分析',
      coarse_screening_and_inspection_trigger: '仅供粗筛及触发补检' }[unit.prediction.engineering_role];
    const catalog = unit.treatments.flatMap(t => t.obstacles.filter(o => o.rule_id === t.treatment_id)
      .map(o => '<p>' + esc(methods.get(t.treatment_id)?.label ?? t.treatment_id)
        + ' · ' + esc(o.field === 'highway_grade' ? '道路等级' : o.field) + '　'
        + esc(gradeName(o.actual)) + '，目录适用范围为 ' + esc(o.threshold.map(gradeName).join('、')) + '</p>'));
    const clause = rule => `<details><summary>${esc(methods.get(rule.treatment_id)?.label)} · ${esc(rule.standard_version)} ${esc(rule.source_clause_number)}</summary>
      <code>${esc(rule.rule_id)} · ${esc(rule.source_clause_id)}</code>
      <div class="legend">${facts(rule.inputs)}</div>
      ${rule.missing_fields.length ? '<p>待核字段　' + esc(rule.missing_fields.join('、')) + '</p>' : ''}
      ${rule.events.length ? '<pre>' + esc(JSON.stringify(rule.events, null, 2)) + '</pre>' : ''}
      ${quote(rule.source_locator, rule.raw_source_excerpt)}
      ${rule.source_spans.map(s => quote(s.source_locator, s.raw_source_excerpt)).join('')}</details>`;
    body.innerHTML = `<h3>${esc(unit.route_id)} · ${esc(unit.direction)} / ${esc(unit.lane)} · ${stake(unit.start_m)} – ${stake(unit.end_m)}</h3>
      <code>${esc(unit.segment_id)}</code>
      ${queue || role ? '<p>' + [queue, role, unit.full_5_inspection_required && '需补齐五项检测'].filter(Boolean).join(' · ') + '</p>' : ''}
      <h3>原始记录</h3><p>${d.source_record_ids.map(esc).join('　') || '未提供来源编号'}</p>
      <code>${esc(d.source_locator)}<br>${esc(d.detail_locator)}</code>
      <h3>起报年观测</h3><div class="legend">${facts(d.observed_facts)}</div>
      ${catalog.length ? '<h3>工法目录范围排除 · ' + catalog.length + ' 项</h3>' + catalog.join('') : ''}
      <h3>规范触发事件 · ${d.triggered_rules.length} 条规则</h3>
      ${d.triggered_rules.map(clause).join('') || '<p>规范条款未触发排除、预处治或建议偏离事件。待核字段仍需复测。</p>'}
      <h3>其他筛查条款 · ${d.screening_rules.length} 项</h3>
      <p class="note">展开查看核验输入、待核字段和逐字原文。筛查默认条件列于下方。</p>
      <div class="legend">${facts(d.screening_defaults)}</div>
      ${d.screening_rules.map(clause).join('')}
      ${unit.lcca.length ? '<h3>单元工法费用</h3>' + unit.lcca.map(r => `<p>${esc(methods.get(r.treatment_id)?.label)} · ${esc(r.price_ref)} · PVC ${yuan(r.lcca_pvc_yuan)} · EUAC ${yuan(r.lcca_euac_yuan)} / 年　${esc(r.price_proxy || '')}</p>`).join('') : ''}
      <h3>设计与计价依据 · 归档原文</h3>
      ${d.standard_anchors.map(a => quote(a.source + ' · L' + a.line, a.verbatim)).join('')}`;
  };
}
