// S01 only. These synthetic rows never cross the page boundary.
const importReview = (() => {
  const sources = [
    { name: '上行检测.xlsx', sheet: '年度评定', fields: ['起点桩号', '终点桩号', '方向', '车道', '面层', 'PCI'] },
    { name: '下行普查.xlsx', sheet: '路况明细', fields: ['起点(m)', '终点(m)', '行别', '车道号', '材质', '破损评分'] },
    { name: '补充检测.csv', sheet: 'CSV 正文', fields: ['起桩(km)', '止桩(km)', '方向', '车道', '路面类型', '损坏状况指数'] },
  ];
  const rows = [
    ...[87.2, 88.0, 91.3, 92.5, 85.6, 93.1].map((score, i) => [0, i + 2, '上行', 20 + i, 1, '沥青', score]),
    ...[90.6, 89.1, 86.2, 90.1, 88.7, 91.4].map((score, i) => [1, i + 2, '下行', 20 + i, 1, '沥青', score]),
    [2, 2, '上行', 20, 1, '沥青', 83.1],
    [2, 3, '下行', 22, 1, '沥青', 86.2],
    [2, 4, '上行', 23, 2, '水泥', 89.4],
    [2, 5, '下行', 24, 2, '', 92.7],
  ].map(([source, line, direction, km, lane, surface, score]) => ({
    source, line, direction, km, lane, surface, score: score.toFixed(1),
    location: `${direction} K${km}–K${km + 1} · ${lane} 车道`,
  }));
  const labels = { add: '新增', kept: '仅留来源', wait: '待核', out: '排除' };
  const initial = () => ({ selected: [true, true, true], field: 'pending', choice: 'hold', stage: 'edit' });
  let state = initial();

  function inspect() {
    const batch = rows.filter(r => state.selected[r.source]).map(row => ({ ...row }));
    const groups = new Map();
    let conflict, duplicate;
    for (const r of batch) {
      if (!r.surface) {
        r.reason = '材质空白，待核';
        r.result = 'wait';
      } else if (r.surface !== '沥青') {
        r.reason = '非沥青，不纳入';
        r.result = 'out';
      } else if (r.source === 1 && state.field !== 'pci') {
        r.reason = state.field === 'pending' ? '评分映射待确认' : '已忽略评分，缺 PCI';
        r.result = 'wait';
      } else {
        const key = [r.direction, r.km, r.lane].join('/');
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(r);
      }
    }
    // Each synthetic segment has at most two source rows in this single 2025 batch.
    for (const group of groups.values()) {
      const [a, b] = group;
      a.result = 'add';
      a.reason = '采用原表分值';
      if (!b) continue;
      if (a.score === b.score) {
        duplicate = group;
        b.result = 'kept';
        b.reason = '同址同值，保留出处';
      } else {
        conflict = group;
        for (const [index, r] of group.entries()) {
          const chosen = ['base', 'extra'][index] === state.choice;
          r.result = state.choice === 'hold' ? 'wait' : chosen ? 'add' : 'kept';
          r.reason = state.choice === 'hold' ? '同址异值，暂缓' : chosen ? '手动选用' : '冲突原值留存';
        }
      }
    }
    const counts = { add: 0, kept: 0, wait: 0, out: 0 };
    for (const r of batch) counts[r.result]++;
    const pending = state.selected[1] && state.field === 'pending';
    return {
      batch, conflict, duplicate, counts, pending, canReview: counts.add > 0 && !pending,
      files: state.selected.filter(Boolean).length,
    };
  }

  function rawCells(r) {
    const station = km => [`K${km}+000`, km * 1000, km.toFixed(3)][r.source];
    return [station(r.km), station(r.km + 1), r.direction, r.lane, r.surface || '（空白）', r.score];
  }

  function preview(i) {
    const file = sources[i];
    const note = [
      '桩号按 K+米读取，PCI 取原表值。',
      '起止位置以米记录，换算为千米。示例表注注明“破损评分”为原表 PCI。',
      '桩号单位为千米，“损坏状况指数”对应原表 PCI。材质空白的行单独待核。',
    ][i];
    return `<div class="im-modal">
      <p>${file.sheet} · 2025 年同批检测 · 第 1 行为表头</p>
      <div class="scroll-table"><table>
        <thead><tr><th>行</th>${file.fields.map(t => `<th>${t}</th>`).join('')}</tr></thead>
        <tbody>${rows.filter(r => r.source === i).map(r => `<tr><th scope="row">${r.line}</th>
          ${rawCells(r).map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody>
      </table></div>
      <p class="muted small">${note}</p></div>`;
  }

  function sourceList(m) {
    return `<div class="im-files">${sources.map((file, i) => {
      const sel = state.selected[i];
      const n = rows.filter(r => r.source === i).length;
      const mapping = i === 1
        ? `<select data-change="im-field" aria-label="破损评分映射" ${sel ? '' : 'disabled'}>
            ${[['pending','待确认'],['pci','PCI（原表值）'],['ignore','忽略此列']].map(([value, label]) =>
              `<option value="${value}" ${value === state.field ? 'selected' : ''}>${label}</option>`).join('')}
          </select>`
        : '<span class="im-resolved">PCI</span>';
      return `<div class="im-file ${sel ? '' : 'im-off'}">
        <label class="im-check"><input type="checkbox" data-change="im-source" value="${i}" ${sel ? 'checked' : ''}>
          <span>${file.name}<small>${file.sheet} · ${n} 行</small></span></label>
        <div class="im-mapping ${i === 1 && m.pending ? 'im-needs' : ''}">
          ${file.fields[5]} ${icon('ArrowRight', 13)} ${mapping}
        </div>
        ${btn(`im-source-${i}`, '原表', 'btn link im-open', '', `aria-label="查看${file.name}原表"`)}
      </div>`;
    }).join('')}</div>`;
  }

  function totals(m) {
    const pieces = Object.entries(labels);
    return `<div class="im-metrics">
      <div class="im-bar" aria-hidden="true">${pieces.map(([key]) => m.counts[key] ?
        `<span class="im-${key}" style="flex:${m.counts[key]}"></span>` : '').join('')}</div>
      <div class="im-key">${pieces.map(([k, label]) => `<span><i class="im-${k}"></i>${label} <b>${m.counts[k]}</b></span>`).join('')}</div></div>`;
  }

  function pairEvidence(group) {
    return `<div class="im-pair">${group.map(r => `<div>
        <strong>${r.score}</strong><small>${sources[r.source].name}</small>
        <small>${sources[r.source].sheet} · 第 ${r.line} 行 · F${r.line}</small>
        <small>${rawCells(r).slice(0, 2).join(' → ')} · ${r.direction} ${r.lane} 车道 · ${r.surface}</small>
        <span>${sources[r.source].fields[5]} · ${labels[r.result]}</span>
      </div>`).join('')}</div>`;
  }

  function issueButton(action, kind, label, note, verb) {
    return btn(action, `<span class="im-kind im-${kind}">${label}</span><span>${note}</span>
      <span class="im-verb">${verb}${icon('ChevronRight', 14)}</span>`, 'im-issue');
  }

  function differences(m) {
    const chosen = state.choice !== 'hold';
    const issues = [];
    if (m.conflict) {
      const [a,b] = m.conflict;
      const decision = chosen ? `选用 ${state.choice === 'base' ? a.score : b.score}` : '核对原行';
      issues.push(issueButton('im-conflict', chosen ? 'ok' : 'problem', chosen ? '已选' : '冲突',
        `上行 K20–K21 · ${a.score} 与 ${b.score}`, decision));
    }
    if (m.duplicate) issues.push(issueButton('im-duplicate', 'ok', '重复', '下行 K22–K23 · 两处均为 86.2', '核对来源'));
    if (state.selected[2]) issues.push(issueButton('im-surface', 'neutral', '材质', '非沥青 1 行，材质空白 1 行', '查看范围'));
    if (state.selected[1] && state.field === 'ignore') {
      issues.push(issueButton('im-source-1', 'problem', '缺项', '下行 6 行未采用破损评分', '查看原表'));
    }
    return `<div class="im-issues">${issues.join('') || '<p class="muted small">所选表之间未发现重复或冲突。</p>'}</div>`;
  }

  function report(m) {
    return `<div class="im-modal">
      <p>青岚高速西段 · 2025 年 · ${m.files} 份文件，${m.batch.length} 行</p>
      ${totals(m)}
      <div class="scroll-table"><table>
        <thead><tr><th>来源与行号</th><th>位置</th><th>原值</th><th>处理</th><th>原因</th></tr></thead>
        <tbody>${m.batch.map(r => `<tr>
          <td>${sources[r.source].name} · ${r.line}</td><td>${r.location}</td><td>${r.score}</td>
          <td>${labels[r.result]}</td><td>${r.reason}</td></tr>`).join('')}</tbody>
      </table></div>
      <p class="muted small">按同批次、方向、车道和起止桩号对照。仅留来源的行用于追溯，不重复计入路段数。</p>
    </div>`;
  }

  function scene() {
    const m = inspect();
    const { counts: c, files, batch, pending } = m;
    const editing = state.stage === 'edit';
    const cancelled = state.stage === 'cancelled';
    const version = state.stage === 'confirmed' ? 'V2' : 'V1';
    const status = cancelled ? '已取消' : !editing ? '已确认' : !files ? '待选表' :
      pending ? '待核对映射' : !m.canReview ? '待补评分' : '待确认';
    const summary = `新增 ${c.add} 行，仅留来源 ${c.kept} 行，待核 ${c.wait} 行，排除 ${c.out} 行`;
    const answer = cancelled ? '已取消导入。示例项目仍为 <strong>V1</strong>，新增 0 行。' :
      !editing ? `示例版本已从 V1 更新为 <strong>V2</strong>，新增 ${c.add} 行。没有写入真实项目。` :
      !files ? '请先选择需要合并的示例文件，可同时选择多份。' :
      pending ? `已选 ${files} 份文件，共 ${batch.length} 行。请核对下行表的<strong>“破损评分”</strong>，表注建议映射为 <strong>PCI</strong>。` :
      !m.canReview ? '下行表没有可用的 PCI。请核对“破损评分”的映射，或改选其他示例表。' :
      `可新增 <strong>${c.add} 行</strong>。${m.conflict && state.choice === 'hold' ?
        '上行 K20–K21 两处评分不一致，可核对原行或暂缓这两行。' :
        c.wait ? `另有 ${c.wait} 行待核，本次不计入。` : '当前范围没有待核记录。'}`;
    const detailLink = btn('im-report', `逐行清单 ${icon('ArrowUpRight', 14)}`, 'btn link');
    const body = editing ? `<section class="card im-panel">
        <div class="im-head"><h3>示例文件 <span>${files} / 3</span></h3><span>2025 年 · K20–K26</span></div>
        ${sourceList(m)}
        ${files ? `<div class="im-head"><h3>合并预检 <span>${batch.length} 行</span></h3>${detailLink}</div>
          ${totals(m)}${differences(m)}` : ''}
      </section>` : `<section class="card im-panel">
        <div class="im-head"><h3>${cancelled ? '取消前的预检' : '示例确认回执'}</h3>${files ? detailLink : ''}</div>
        ${files ? totals(m) : ''}
        <p class="im-result">${cancelled ? '没有应用任何更改，原始记录和项目版本均保持不变。' :
          `仅 ${c.add} 条有效记录计入此版本。仅留来源、待核与排除的记录均不增加路段数。`}</p>
      </section>`;
    const footer = `<div class="foot-inner im-foot">
      <span>${editing ? pending ? '需确认评分映射' : files ? `拟新增 ${c.add} 行 · 未写入` : '尚未选择文件' :
        `示例 ${version} · ${status}`}</span>
      <div>${editing ? btn('im-cancel','取消导入') + btn('im-review', '预览确认', 'btn primary', '',
        m.canReview ? '' : 'disabled') : btn('im-reset',`${icon('RotateCcw', 15)} 重新演示`)}</div>
    </div>`;
    const presence = files > 0;
    const steps = [
      { title:'选择来源', note:`${files} 份文件 · ${batch.length} 行`,
        detail:presence ? sources.filter((_, i) => state.selected[i]).map(f => f.name).join('、') : '请勾选示例文件。',
        kind:presence ? 'done' : 'idle' },
      { title:'核对字段', note:pending ? '破损评分待确认' : presence ? '已核对所选表头' : '等待选表',
        detail:state.selected[1] ? `下行桩号由米换算为千米。${pending ? '表注建议将破损评分映射为 PCI。' :
          state.field === 'pci' ? '采用原表 PCI。' : '跳过评分列，下行 6 行待核。'}` : '按示例表头映射原表评分与桩号。',
        kind:pending ? 'warn' : presence ? 'done' : 'idle' },
      { title:'对照同址记录', note:presence ? `${c.wait} 行待核 · ${c.out} 行排除` : '等待选表',
        detail:presence ? summary + '。' : '同批次按方向、车道和起止桩号匹配。',
        kind:c.wait ? 'warn' : presence ? 'done' : 'idle' },
      { title:editing ? '等待人工确认' : cancelled ? '已取消导入' : '已确认示例版本',
        note:editing ? '尚未写入' : cancelled ? 'V1 保持不变' : `V1 → V2 · 新增 ${c.add} 行`,
        detail:'只演示页面内的版本变化，刷新后恢复原样。',
        kind:editing ? 'idle' : 'done' },
    ];
    const evidence = sources.flatMap((f, i) => state.selected[i] ?
      [{ title:f.name, note:f.sheet + ' · 示例原表', action:`im-source-${i}`, icon:'Sheet' }] : []);
    const artifacts = presence ? [{
      title:cancelled ? '取消前的预检' : editing ? '资料质量单' : '示例确认回执',
      note:`${batch.length} 行 · ${cancelled ? '未生效' : status}`, action:'im-report', icon:'ListChecks',
    }] : [];
    return { question:'把这几份检测表合在一起，先看哪些记录有问题。', answer, body, footer,
      steps, evidence, artifacts, version, status, turn:'多表导入' };
  }

  function action(key, value) {
    const m = inspect();
    if (key.startsWith('im-source-')) {
      const i = Number(key.slice('im-source-'.length));
      if (sources[i]) openModal(`示例原表 · ${sources[i].name}`, preview(i), true);
      return;
    }
    if (key === 'im-report') {
      openModal(state.stage === 'cancelled' ? '示例预检 · 已取消' :
        state.stage === 'confirmed' ? '示例确认回执 · V2' : '示例资料质量单', report(m), true);
      return;
    }
    if (key === 'im-reset') {
      state = initial();
      render();
      announce('已恢复导入示例。');
      return;
    }
    if (state.stage !== 'edit') return;
    if (key === 'im-conflict' && m.conflict) {
      openModal('示例冲突 · 上行 K20–K21', `<div class="im-modal">
        <p>同批次、同一车道，两张原表的 PCI 不一致。</p>${pairEvidence(m.conflict)}
        <p class="muted small">默认两行都暂缓。选用一行后，另一行仅保留为来源。</p>
        <div class="im-actions">${[['hold','暂缓两行'],['base','采用 87.2'],['extra','采用 83.1']]
          .map(([v, txt]) => btn('im-choose', txt, state.choice === v ? 'btn primary' : 'btn', v,
            `aria-pressed="${state.choice === v}"`)).join('')}</div></div>`);
      return;
    }
    if (key === 'im-duplicate' && m.duplicate) {
      openModal('示例重复 · 下行 K22–K23', `<div class="im-modal">
        <p>同批次、同一车道，PCI 均为 86.2。两处来源均保留，只新增一行。</p>
        ${pairEvidence(m.duplicate)}</div>`);
      return;
    }
    if (key === 'im-surface') {
      openModal('示例范围 · 材质复核', `<div class="im-modal">
        <p>补充检测.csv · 第 4 行 · 上行 K23–K24 · 2 车道</p>
        <p class="muted">E4 为“水泥”，超出沥青路面范围，排除该行。</p>
        <p>补充检测.csv · 第 5 行 · 下行 K24–K25 · 2 车道</p>
        <p class="muted">E5 为空，保留待核。需补查路面材质，不能按沥青推定。</p>
      </div>`);
      return;
    }
    if (key === 'im-review' && m.canReview) {
      openModal('示例版本 · 确认前预览', `<div class="im-modal">
        <p>确认后，示例版本将从 V1 变为 V2，新增 <strong>${m.counts.add} 行</strong>。</p>
        ${totals(m)}
        <p>${m.counts.kept} 行仅保留来源，${m.counts.wait} 行待核，${m.counts.out} 行排除。原件和旧版本保持不变。</p>
        <p class="muted small">仅在此页面演示，不会写入真实项目。</p>
        <div class="im-actions">${btn('im-cancel','取消导入')}${btn('im-confirm','确认示例导入','btn primary')}</div>
      </div>`);
      return;
    }
    if (key === 'im-choose' && m.conflict && ['base','extra','hold'].includes(value)) state.choice = value;
    else if (key === 'im-confirm' && m.canReview) state.stage = 'confirmed';
    else if (key === 'im-cancel') state.stage = 'cancelled';
    else return;
    closeModal();
    render();
    announce(state.stage === 'edit' ? '已更新冲突处理和合并数量。' :
      state.stage === 'cancelled' ? '导入已取消，版本仍为 V1。' : '已确认示例导入，版本为 V2。');
  }

  function change(el) {
    if (state.stage !== 'edit') return;
    if (el.dataset.change === 'im-source') {
      const i = Number(el.value);
      state.selected[i] = el.checked;
      if (i === 0 || i === 2) state.choice = 'hold';
    } else if (el.dataset.change === 'im-field') {
      state.field = el.value;
    } else return;
    render();
    const m = inspect();
    announce(`已选 ${m.files} 份文件，拟新增 ${m.counts.add} 行，待核 ${m.counts.wait} 行。`);
  }
  return { scene, action, change };
})();

function importScene() { return importReview.scene(); }
function importAction(action, value) { importReview.action(action, value); }
function importChange(el) { importReview.change(el); }
