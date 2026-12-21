// S01 手算示例。金额以元保存，只在展示时换成万元。四种组合均在本页内比较。
const budgetExample = (() => {
  const projects = [
    { id: 'A', section: '上行 K1–K2', method: '工法甲', price: 24, prep: 10000, gain: 2 },
    { id: 'B', section: '上行 K4–K5', method: '工法乙', price: 20, prep: 4000, gain: 1 },
  ].map(p => ({ ...p, area: 1000 * 3.5, entry: 6000, cost: 1000 * 3.5 * p.price + p.prep + 6000 }));
  const followup = [
    { id: 'C', section: '下行 K1–K2', label: '优先调查', note: '层位证据冲突',
      reason: '病害层位与结构证据有冲突。先复核同址资料，明确病因后再判断工法是否适用。调查费另估，不占本次施工额度。' },
    { id: 'D', section: '下行 K4–K5', label: '继续观察', note: '现状未触发',
      reason: '现状未触发处治，下一年度仍可能波动。保留在跟踪表，复测后再研判，暂不列施工费用。' },
  ];
  const options = [[], [projects[0]], [projects[1]], projects].map(items => ({
    ids: items.map(item => item.id),
    cost: items.reduce((sum, item) => sum + item.cost, 0),
    gain: items.reduce((sum, item) => sum + item.gain, 0),
  }));
  const sumCost = options[3].cost;
  const wan = yuan => String(yuan / 10000);
  const money = yuan => `${wan(yuan)} 万元`;
  const yuanText = v => v.toLocaleString('zh-CN');
  const names = ids => ids.join('、') || '暂不安排';
  const amount = value => Math.round(value * 10000);

  function snapshot(limit) {
    const best = options.reduce((a, b) => b.cost <= limit && b.gain > a.gain ? b : a);
    return Object.freeze({ ...best, limit, left: limit - best.cost });
  }

  // 回看只更换视图指针。原版和调整后的快照彼此独立。
  const original = snapshot(amount(15.5));
  let current = original;
  let reviewing = false;
  const visible = () => reviewing ? original : current;

  function decision(p, plan) {
    const selected = plan.ids.includes(p.id);
    if (selected && plan.ids.length === 2) return '两段合计 18 万元，年度资金足够。两处分别进场。';
    if (selected && p.id === 'B') return `A 单项超出预算 ${money(projects[0].cost - plan.limit)}，B 可以单独实施。`;
    if (selected) return '两段无法在同一年全部安排。A 的情景增益为 2 公里·年，高于 B 的 1 公里·年。';
    if (p.cost > plan.limit) return `单项超出预算 ${money(p.cost - plan.limit)}。预算至少达到 ${money(p.cost)} 才能单独实施。`;
    return `B 可单独实施，但情景增益低于 A。保留 A 时还差 ${money(sumCost - plan.limit)} 才能同年纳入 B。`;
  }

  function answer(plan) {
    const { ids, left, limit, cost } = plan;
    if (!ids.length) return `<strong>A 退出，本年暂不安排施工，剩余 ${money(left)}。</strong>费用最低的 B 仍差 ${money(projects[1].cost - limit)}。`;
    const lead = `<strong>${ids.length === 2 ? 'A、B 均可安排' : '先安排 ' + ids[0]}，预计 ${money(cost)}，剩余 ${money(left)}。</strong>`;
    if (reviewing) return `${lead}正在回看原版，当前预算仍为 ${money(current.limit)}。`;
    if (ids.length === 2) return `${lead}与原版相比，B 加入，A 保留。C 先调查，D 继续观察。`;
    if (ids[0] === 'B') return `${lead}A 单项超出预算 ${money(projects[0].cost - limit)}，因此 A 退出、B 加入。`;
    return `${lead}A 的情景增益更高，B 同年实施还差 ${money(sumCost - limit)}。C 先调查，D 继续观察。`;
  }

  function allocation(plan) {
    const parts = projects.filter(p => plan.ids.includes(p.id)).map(p => ({ label: p.id, cost: p.cost }));
    parts.push({ label: '余额', cost: plan.left });
    const className = v => v.label === '余额' ? 'bd-free' : 'bd-' + v.label;
    const legend = parts.map(v => `<span><i class="${className(v)}"></i>${v.label} ${wan(v.cost)} 万</span>`).join('');
    const track = parts.filter(v => v.cost).map(v => `<i class="${className(v)}" style="width:${v.cost / plan.limit * 100}%"></i>`).join('');
    return `<div class="bd-allocation">
      <div class="bd-legend">${legend}<span class="bd-gain">情景增益 ${plan.gain} 公里·年</span></div>
      <div aria-hidden="true" class="bd-track">${track}</div>
    </div>`;
  }

  function rows(plan) {
    return [...projects, ...followup].map(p => {
      const selected = plan.ids.includes(p.id);
      const label = p.label || (selected ? '安排' : '暂缓');
      const note = p.note || `${p.method} · ${money(p.cost)}`;
      const labelClass = selected ? 'bd-chosen' : p.id === 'C' ? 'bd-warn' : '';
      const item = `<b class="bd-mark ${selected ? 'bd-' + p.id : ''}">${p.id}</b>
        <span class="bd-location">${p.section}</span><span class="bd-note">${note}</span>
        <span class="bd-verdict ${labelClass}">${label}</span>${icon('ChevronRight', 15)}`;
      return btn('bd-item', item, 'bd-row', p.id, `aria-label="${p.id} ${p.section}，${note}，${label}，查看原因"`);
    }).join('');
  }

  function body(plan) {
    const history = reviewing
      ? btn('bd-return', `${icon('ArrowLeft', 14)} 返回当前 ${wan(current.limit)} 万`, 'btn link')
      : btn('bd-original', `${icon('History', 14)} 回看原版 15.5 万`, 'btn link');
    return `<section class="card bd-card">
      <div class="bd-heading"><h3>${reviewing ? '原版' : '年度预算'} ${money(plan.limit)}</h3>${history}</div>
      ${allocation(plan)}
      <div class="bd-list">${rows(plan)}</div>
      <div class="bd-tools">
        ${btn('bd-cost', icon('Calculator', 15) + ' 核对量价', 'btn link')}
        ${btn('bd-options', '比较 4 种组合', 'btn link')}
        ${btn('bd-diff', '对照原版', 'btn link')}
      </div>
    </section>`;
  }

  function footer() {
    if (reviewing) return `<div class="foot-inner bd-readonly"><span>${icon('LockKeyhole', 15)} 原版只读</span>
      ${btn('bd-return', '返回当前 ' + wan(current.limit) + ' 万', 'btn primary')}</div>`;
    const presets = [9, 15.5, 18].map(v => btn('bd-set', v + ' 万', 'btn bd-preset', v,
      `aria-pressed="${amount(v) === current.limit}"`)).join('');
    return `<div class="foot-inner bd-footer">
      <div class="bd-presets" role="group" aria-label="选择预算示例">${presets}</div>
      <div class="bd-custom">
        <label><input id="bd-amount" type="number" min="0" max="999.9" step="0.1" required inputmode="decimal" aria-label="年度预算，单位万元" data-change="bd-amount" value="${wan(current.limit)}">万元</label>
        ${btn('bd-apply', '调整预算', 'btn primary')}
      </div>
    </div>`;
  }

  function quantities() {
    return `<div class="bd-detail">
      <p>每段长 1,000 m，宽 3.5 m，面积 3,500 m²。两段不相连，分别计一次进场费。</p>
      ${projects.map(p => `<section><h3>${p.id}　${p.section}　${p.method}</h3>
        <dl>
          <div><dt>3,500 m² × ${p.price} 元/m²</dt><dd>${yuanText(p.area * p.price)} 元</dd></div>
          <div><dt>预处理</dt><dd>${yuanText(p.prep)} 元</dd></div>
          <div><dt>进场一次</dt><dd>${yuanText(p.entry)} 元</dd></div>
          <div><dt>小计</dt><dd><strong>${money(p.cost)}</strong></dd></div>
        </dl></section>`).join('')}
      <p class="notice">同年安排 A、B 共需 ${money(sumCost)}，包含两次进场费，合计 12,000 元。</p>
      <p class="muted small">金额为合成示例。C 的调查费另估，D 只跟踪。</p>
    </div>`;
  }

  function optionsTable(plan) {
    return `<div class="bd-detail">
      <p>${money(plan.limit)} 以内，优先保留情景增益最高的组合。A、B 都具备示例施工条件，无其他必做项目。</p>
      <div class="scroll-table"><table class="bd-table">
        <thead><tr><th>组合</th><th>费用<br>万元</th><th>增益<br>公里·年</th><th>比选结果</th></tr></thead>
        <tbody>${options.map(o => `<tr class="${o.ids === plan.ids ? 'bd-best' : ''}">
          <td>${o.ids.join('＋') || '不施工'}</td><td>${wan(o.cost)}</td><td>${o.gain}</td>
          <td>${o.ids === plan.ids ? '选用' : o.cost > plan.limit ? '差 ' + wan(o.cost - plan.limit) + ' 万' : '增益较低'}</td>
        </tr>`).join('')}</tbody>
      </table></div>
      <p class="muted small">情景增益按规划期内相对基线增加的达标里程逐年相加。数值来自合成假设，不代表实测效果。</p>
    </div>`;
  }

  function difference() {
    const { ids, limit } = current;
    const delta = [];
    if (!ids.includes('A')) delta.push(`A 退出，单项超出预算 ${money(projects[0].cost - limit)}。`);
    if (ids.includes('B')) delta.push(`B 加入，${ids.length === 2 ? '年度资金已覆盖两段。' : '可在新预算内单独实施。'}`);
    if (!delta.length) delta.push('施工安排不变，仍保留 A，暂缓 B。');
    const fields = [
      ['年度预算', p => money(p.limit)], ['安排项目', p => names(p.ids)],
      ['预计支出', p => money(p.cost)], ['余额', p => money(p.left)],
      ['情景增益', p => p.gain + ' 公里·年'],
    ];
    return `<div class="bd-detail"><p>${delta.join('')}</p>
      <div class="scroll-table"><table class="bd-table">
        <thead><tr><th>项目</th><th>原版</th><th>当前</th></tr></thead>
        <tbody>${fields.map(([label, fn]) => `<tr><th>${label}</th><td>${fn(original)}</td><td>${fn(current)}</td></tr>`).join('')}</tbody>
      </table></div>
      <p class="muted small">C 先调查，D 继续跟踪。检测、基线预测和工法假设均沿用原版。回看不改当前预算。</p>
    </div>`;
  }

  function detail(id, plan) {
    const p = [...projects, ...followup].find(item => item.id === id);
    if (!p) return;
    const facts = p.cost
      ? `<p>${p.method}，估算 ${money(p.cost)}，情景增益 ${p.gain} 公里·年。</p>
        <p>${decision(p, plan)}</p>
        <p class="muted small">3,500 m² × ${p.price} 元/m² ＋ 预处理 ${yuanText(p.prep)} 元 ＋ 进场 ${yuanText(p.entry)} 元。</p>`
      : `<p>${p.reason}</p>`;
    const verdict = p.label || (plan.ids.includes(id) ? '安排' : '暂缓');
    openModal(`${id}　${p.section}`, `<div class="bd-detail"><h3>${verdict}　预算 ${money(plan.limit)}</h3>${facts}</div>`);
  }

  function scene() {
    const plan = visible();
    const limit = money(plan.limit);
    const currentLabel = money(current.limit);
    const steps = reviewing ? [
      { title: '定位原版', note: '示例 · 初始预算 15.5 万元', detail: '从本页保留的第一份情景中读取 A、B 的比选结果。', kind: 'done' },
      { title: '只读回看', note: '未重新比选', detail: `当前预算仍为 ${currentLabel}。返回当前情景后可以继续调整。`, kind: 'done' },
    ] : [
      { title: '核对年度预算', note: `示例 · ${limit}`, detail: '青岚高速西段，4 个沥青路段。仅调整施工额度，检测、基线和工法假设不变。', kind: 'done' },
      { title: '区分施工和调查', note: 'A、B 进入比选', detail: 'C 的证据冲突，先调查。D 继续观察。两段都不分配施工费用。', kind: 'done' },
      { title: '分段核对费用', note: 'A 为 10 万，B 为 8 万', detail: '上行 K1–K2 与 K4–K5 不相连，每处进场费 6,000 元。', kind: 'done' },
      { title: '对比 4 种组合', note: `${names(plan.ids)}，余额 ${money(plan.left)}`, detail: `比较不施工、A、B 和 A＋B。预算内最高情景增益为 ${plan.gain} 公里·年。`, kind: 'done' },
    ];
    return {
      question: reviewing ? '只看刚才的 15.5 万方案。' : plan === original ? '这四段明年先做哪些？预算有 15.5 万元。' : `如果年度预算改为 ${limit} 呢？`,
      answer: answer(plan), body: body(plan), footer: footer(), steps,
      evidence: [
        { title: '分段量价明细', note: '工程量、单价与两次进场费', action: 'bd-cost', icon: 'Calculator' },
        { title: '调查与跟踪依据', note: 'C 的冲突与 D 的复测条件', action: 'bd-followup', icon: 'FileSearch' },
      ],
      artifacts: [
        { title: '年度组合比选表', note: `${limit} · 4 种组合`, action: 'bd-options', icon: 'Sheet' },
        { title: '预算调整对照表', note: `原版 15.5 万与当前 ${currentLabel}`, action: 'bd-diff', icon: 'ArrowRightLeft' },
      ],
      version: 'V3', status: reviewing ? '只读回看' : '预算比选',
      turn: reviewing ? '原版 · 15.5 万' : `当前 · ${wan(plan.limit)} 万`,
    };
  }

  function setLimit(value) {
    if (reviewing || !Number.isFinite(value) || value < 0 || value > 999.9) return;
    current = amount(value) === original.limit ? original : snapshot(amount(value));
    render();
    announce(`预算调整为 ${money(current.limit)}。${names(current.ids)}，剩余 ${money(current.left)}。`);
  }

  function validate(el) {
    el.setCustomValidity('');
    if (!el.validity.valid) el.setCustomValidity('请输入 0 到 999.9 之间的万元金额，最多一位小数。');
    return el.validity.valid;
  }

  function action(key, value) {
    switch (key) {
      case 'bd-set': return setLimit(Number(value));
      case 'bd-apply': {
        const input = document.getElementById('bd-amount');
        if (!input) return;
        if (!validate(input)) return input.reportValidity();
        return setLimit(input.valueAsNumber);
      }
      case 'bd-original':
      case 'bd-return':
        reviewing = key === 'bd-original';
        render();
        return announce(`${reviewing ? '正在回看原版。' : '已返回当前方案。'}当前预算为 ${money(current.limit)}。`);
      case 'bd-cost': return openModal('分段量价明细', quantities());
      case 'bd-options': return openModal('年度组合比选', optionsTable(visible()));
      case 'bd-diff': return openModal('预算调整对照', difference());
      case 'bd-item': return detail(value, visible());
      case 'bd-followup': return openModal('调查与跟踪依据', `<div class="bd-detail">${followup.map(p =>
        `<section><h3>${p.id}　${p.section}　${p.label}</h3><p>${p.reason}</p></section>`).join('')}</div>`);
    }
  }

  return { scene, action, validate };
})();

function budgetScene() { return budgetExample.scene(); }
function budgetAction(action, value) { return budgetExample.action(action, value); }
function budgetChange(el) { if (el.dataset.change === 'bd-amount') budgetExample.validate(el); }

document.addEventListener('keydown', event => {
  if (event.target.id === 'bd-amount' && event.key === 'Enter' && !event.isComposing) {
    event.preventDefault();
    budgetAction('bd-apply');
  }
});
