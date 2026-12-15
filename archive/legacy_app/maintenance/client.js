'use strict';
const $ = (id) => document.getElementById(id);
const paths = {
  plus: 'M12 5v14M5 12h14',
  layers: 'm12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
  calendar: 'M4 5h16v16H4zM8 3v4m8-4v4M4 10h16M8 14h2m4 0h2m-8 3h2',
  external: 'M7 17 17 7M8 7h9v9',
  box: 'm3 7 9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5',
  trash: 'M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15m-8 5v6m4-6v6',
  info: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 11v5m0-9v.3',
  menu: 'M3 4h18v16H3zM9 4v16',
  panel: 'M3 4h18v16H3zM15 4v16',
  download: 'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
  pin: 'M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 1 1 14 0M14.5 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',
  shield: 'm12 2 8 3v6q0 7-8 11-8-4-8-11V5zM8.5 12l2.5 2.5 5-5',
  up: 'M12 20V4m-7 7 7-7 7 7',
  stop: 'M6 6h12v12H6z',
  note: 'M5 3h10l4 4v14H5zM14 3v6h5M9 13h6m-6 4h4',
  chart: 'M4 3v17h17M9 15V9m5 6V5m5 10v-4',
  branch:
    'M6 17V7m0 8c0-5 12-1 12-8M8 5a2 2 0 1 1-4 0 2 2 0 1 1 4 0M20 5a2 2 0 1 1-4 0 2 2 0 1 1 4 0M8 19a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  close: 'M6 6l12 12M18 6 6 18',
  back: 'M20 12H4m7-7-7 7 7 7',
  chat: 'M4 4h16v13H9l-5 4z',
};
const icon = (name) =>
  `<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
document
  .querySelectorAll('[data-icon]')
  .forEach((b) => b.insertAdjacentHTML('afterbegin', icon(b.dataset.icon)));
const esc = (s) =>
  String(s ?? '').replace(
    /[&<>"']/g,
    (c) =>
      ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
      })[c]
  );
const small = () => innerWidth <= 760;
if (small()) document.body.classList.add('fold');
window.matchMedia('(max-width:760px)').addEventListener('change', (e) => {
  document.body.classList.toggle('fold', e.matches);
});

let meta,
  threads = [],
  legacy = [],
  thread,
  timer,
  delay,
  poll,
  prepared = '',
  previewOpen = false,
  activeView,
  sending = false,
  loading = 0;
const styles = { two_sentences: '两句话', checklist: '清单式' };
const openModel = () =>
  meta.provider.ready && (meta.provider.limit == null || meta.provider.used < meta.provider.limit);
const running = () => ['running', 'accepted'].includes(thread.state);
const locked = () => thread.read_only || !!thread.pending || running() || sending;
const all = () => thread.turns.flatMap((t, i) => t.results.map((r, j) => ({ ...r, i, j })));
const lengthOf = (r) => r.row_count ?? r.rows?.length ?? 0;
const orderOf = (r) =>
  r.tool === 'query' && r.operation
    ? r.operation.sort === 'ratio'
      ? '按占比'
      : r.operation.measure && r.operation.measure !== 'units'
        ? '按长度'
        : '按数量'
    : '';
const tableLabel = (r) => [r.title, orderOf(r)].filter(Boolean).join(' · ');
const cursorKey = 'maintenance-session-cursor';
function toast(text) {
  $('toast').textContent = text;
  $('toast').hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => ($('toast').hidden = true), 4400);
}
function notice(text = '', retry) {
  const el = $('sync');
  el.hidden = !text;
  el.textContent = text;
  if (retry) {
    const b = document.createElement('button');
    b.textContent = '重新连接';
    b.onclick = retry;
    el.append(b);
  }
}
function cursor(value) {
  try {
    if (value === undefined) return JSON.parse(sessionStorage.getItem(cursorKey) || '{}');
    sessionStorage.setItem(cursorKey, JSON.stringify(value));
  } catch {
    return {};
  }
}
function save() {
  if (!thread.legacy)
    cursor({
      task: thread.task_id,
      seq: thread.latest_seq,
      view: activeView?.view_id,
      page: activeView?.page,
      annual_filter: activeView?.annual_filter,
    });
}
async function request(path, body, method = body ? 'POST' : 'GET', refresh = true) {
  const r = await fetch('/api/' + path, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-Workspace': meta.token },
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store',
  });
  if (r.status === 403 && refresh) {
    const fresh = await (await fetch('/api/workspace', { cache: 'no-store' })).json();
    if (fresh.plan !== meta.plan) throw Error('计划已换版，请刷新后在当前版重新选择范围。');
    meta = fresh;
    return request(path, body, method, false);
  }
  if (!r.ok) {
    const e = Error((await r.json().catch(() => ({}))).message || '本机服务未通过校验。请刷新页面。');
    e.status = r.status;
    throw e;
  }
  if (path.includes('/bundle?') || path.includes('/csv?') || path.includes('/markdown')) return r.blob();
  return r.json();
}
function status(p) {
  meta.provider = p;
  const open = openModel();
  $('notice').textContent = thread.read_only
    ? '只读记录 · 可查阅、导出，继续工作请新建对话。'
    : open
      ? 'DeepSeek · 发送前请核对脱敏预览，模型按实际用量计费。'
      : '本地模式 · 支持取证、诊断、试排和年度稿。开放式对话需连接模型。';
  $('quota').textContent = p.ready
    ? 'DeepSeek · 已请求 ' + p.used + (p.limit == null ? '' : ' / ' + p.limit) + ' 次'
    : p.local_only
      ? '模型已停用 · 本地模式'
      : '模型未配置 · 本地模式';
  document.querySelector('.signal').classList.toggle('off', !open);
  const stop = running() || !!thread.pending;
  $('amend').hidden = !stop || thread.read_only;
  $('amend').disabled = sending || !prepared || !$('question').value.trim();
  $('send').disabled = sending || thread.read_only || (!stop && (!prepared || !$('question').value.trim()));
  $('send').innerHTML = icon(stop ? 'stop' : 'up');
  $('send').title = stop ? '取消当前任务' : '发送任务';
  $('send').setAttribute('aria-label', $('send').title);
  $('route').disabled = !!locked();
  $('question').disabled = !!(thread.read_only || sending);
  $('question').placeholder = thread.read_only
    ? '此记录只供查阅和导出'
    : thread.pending
      ? '请选择上方选项，也可输入新的要求'
      : running()
        ? '可补充要求，例如“只看广云”'
        : open
          ? '说说你的目标，或提出一个需要一起分析的问题…'
          : activeView
            ? '可问“第二行”或“本页第二行”…'
            : '描述养护任务，或打开本地工具查询…';
  $('clear').disabled = !thread.task_id || sending;
  $('hint').textContent = stop ? '取消本轮' : '↵ 发送';
}
function historyList() {
  const button = (t, i, old = false) =>
    `<button class="${(old ? t === thread : thread.task_id === t.task_id) ? 'selected' : ''}" data-thread="${i}" ${old ? 'data-old' : ''} title="${esc(t.title)}">${icon('chat')}<span>${esc(t.title)}</span>${t.state === 'waiting_input' ? '<i>待选</i>' : ['running', 'accepted'].includes(t.state) ? '<i>执行中</i>' : ''}</button>`;
  $('history').innerHTML =
    threads.map((t, i) => button(t, i)).join('') +
      (legacy.length
        ? '<div class="sub">旧版记录 · 只读</div>' + legacy.map((t, i) => button(t, i, true)).join('')
        : '') || '<div class="empty">对话将保存在本机</div>';
  $('count').textContent = all().length;
  $('header').textContent = thread.title || '养护决策';
  $('year').textContent = thread.legacy
    ? '旧版记录'
    : thread.read_only
      ? '历史版 · 只读'
      : thread.ctx.scenario_id
        ? '假设试排 · 未发布'
        : meta.year + ' 年度草案';
}
function scope() {
  const route = thread.ctx.route || '';
  $('route').innerHTML =
    '<option value="">全路网</option>' +
    meta.routes.map((r) => `<option value="${esc(r.id)}">${esc(r.name)}</option>`).join('');
  if (route.includes(',')) $('route').add(new Option('已选 ' + route.split(',').length + ' 个路段', route));
  $('route').value = route;
  const view = all().find((v) => v.view_id && v.view_id === activeView?.view_id),
    f = activeView?.annual_filter;
  const caption =
    f && view?.annual
      ? [
          meta.routes.find((x) => x.id === f.route)?.name || view.receipt.scope_label,
          view.annual.sheets[f.sheet],
          f.month ? f.month + ' 月' : '',
        ]
          .filter(Boolean)
          .join(' · ')
      : view
        ? tableLabel(view)
        : '';
  $('focus').innerHTML =
    (thread.ctx.ref ? '<button id="unselect" title="取消单元选区">已选 · 核查单元 ×</button>' : '') +
    (view
      ? `<button id="open-focus" title="打开用于追问的表">第 ${view.revision} 轮 · ${esc(caption)} · 第 ${activeView.page} 页</button><button id="unpin" aria-label="取消表格选区">×</button>`
      : '');
  if ($('unselect'))
    $('unselect').onclick = () => {
      thread.ctx.ref = '';
      scope();
    };
  if (view) {
    $('open-focus').onclick = () => showResult(view.i, view.j, activeView.page, 0, f);
    $('unpin').onclick = () => {
      activeView = null;
      scope();
      save();
    };
  }
  status(meta.provider);
}
function asTurn(t) {
  return {
    question: t.question,
    revision: t.revision,
    steps: [],
    results: [],
    explicit: t.local,
    local: t.local,
    answer: '',
  };
}
function merge(data) {
  if (data.latest_seq < (thread.latest_seq || 0)) return;
  for (const e of data.events) {
    if (e.seq <= (thread.latest_seq || 0)) continue;
    if (e.type === 'accepted') thread.turns.push(asTurn(e));
    const t = thread.turns.at(-1);
    if (e.type === 'step') {
      t.steps.push(e);
      if (e.card) t.local = false;
      if (e.local) t.local = true;
    }
    if (e.type === 'result') t.results.push(e.result);
    if (e.type === 'done')
      Object.assign(t, {
        answer: e.answer,
        withheld: e.withheld,
        citation: e.citation,
        style: e.style,
        local: e.local,
        bindings: e.bindings,
        checks: e.checks,
        composed: e.composed,
        usage: e.usage,
        gaps: e.gaps,
      });
    if (e.type === 'pause' || e.type === 'clarify') t.pause = e.message;
    if (e.type === 'resolved') t.pause = '已选择 ' + e.name;
    thread.latest_seq = e.seq;
  }
  const { events, context, ...props } = data;
  Object.assign(thread, props, { ctx: context });
  if (
    !thread.read_only &&
    activeView &&
    !all().some((v) => v.view_id === activeView.view_id && v.scope === context.route)
  )
    activeView = null;
}
async function refreshList() {
  threads = (await request('threads')).threads;
  historyList();
}
function reset(existing) {
  clearTimeout(poll);
  loading++;
  activeView = null;
  thread = existing || { turns: [], ctx: { plan: meta.plan, route: '', ref: '' }, revision: 0 };
  $('drawer').hidden = true;
  $('question').value = '';
  previewOpen = false;
  notice();
  updateDraft();
  render();
  scope();
  historyList();
  if (small()) document.body.classList.add('fold');
}
function fresh() {
  if (sending) return;
  reset();
  save();
  $('question').focus();
}
async function reopen(id, remembered = {}, keepDraft = false) {
  if (sending) return;
  const ticket = ++loading;
  clearTimeout(poll);
  try {
    const data = await request('tasks/' + id);
    if (loading !== ticket) return;
    const draft = keepDraft ? $('question').value : '';
    reset();
    merge(data);
    const target = all().find(
      (v) => v.view_id === (remembered.view || thread.ctx.view_id) && v.scope === thread.ctx.route
    );
    if (target && !thread.read_only)
      activeView = {
        artifact_id: target.artifact_id,
        view_id: target.view_id,
        page: remembered.page || 1,
        annual_filter: remembered.annual_filter,
      };
    scope();
    render();
    historyList();
    save();
    if (draft) setDraft(draft);
    if (running()) watch(thread);
    if (thread.read_only) notice('这次对话属于原计划。可查看旧成果，继续工作请在当前版新建对话。');
  } catch (e) {
    toast(e.message);
    if (e.status === 404) {
      fresh();
      await refreshList();
    }
  }
}
async function watch(current) {
  clearTimeout(poll);
  if (thread !== current) return;
  try {
    const data = await request(`tasks/${current.task_id}/events?after=${current.latest_seq || 0}`);
    if (thread !== current || data.revision < current.revision) return;
    const before = current.latest_seq || 0;
    merge(data);
    notice();
    save();
    if (before !== current.latest_seq) {
      render();
      scope();
      historyList();
    }
    if (running()) {
      poll = setTimeout(() => watch(current), 300);
      return;
    }
    await refreshList();
    if (thread !== current) return;
    const p = await (await fetch('/api/workspace', { cache: 'no-store' })).json();
    if (thread !== current) return;
    status(p.provider);
    const last = thread.turns.at(-1);
    if (last?.results.length && !thread.read_only) {
      const r = last.results.at(-1);
      if (lengthOf(r)) activeView = { artifact_id: r.artifact_id, view_id: r.view_id, page: 1 };
      scope();
      save();
      if (innerWidth > 1150 || last.explicit || r.annual || r.tool === 'check_register')
        await showResult(thread.turns.length - 1, last.results.length - 1);
    }
    if (last?.answer?.includes('偏好') || last?.question?.includes('以后')) await loadStyle();
  } catch (e) {
    if (thread !== current) return;
    if (e.status === 409 || e.status === 404) {
      toast(e.message);
      return reopen(current.task_id);
    }
    notice('连接已断开，正在按进度重新读取。', () => watch(current));
    poll = setTimeout(() => watch(current), 1700);
  }
}
async function submit(fields = {}, verb = 'turns', saved) {
  if (sending || thread.read_only || (!saved && verb === 'turns' && locked()))
    return toast('请先完成当前操作或新建对话。');
  const current = thread;
  const data = saved || {
    ...fields,
    plan: meta.plan,
    expected_revision: thread.revision || 0,
    request_id: crypto.randomUUID(),
  };
  const path = thread.task_id ? 'tasks/' + thread.task_id + '/' + verb : 'tasks';
  const submitted = data.text;
  sending = true;
  status(meta.provider);
  notice('正在本机保存本轮任务…');
  try {
    const receipt = await request(path, data);
    if (thread !== current) return;
    thread.task_id = receipt.task_id;
    thread.thread_id = receipt.thread_id;
    thread.revision = receipt.revision;
    thread.state = 'accepted';
    if (submitted) $('question').value = '';
    if (small()) {
      $('drawer').hidden = true;
      document.body.classList.add('fold');
    }
    sending = false;
    previewOpen = false;
    updateDraft();
    save();
    await watch(current);
  } catch (e) {
    sending = false;
    status(meta.provider);
    if (e.status === 409) {
      notice();
      toast(e.message);
      if (thread.task_id) await reopen(thread.task_id, {}, true);
    } else if (e.status) {
      notice();
      toast(e.message);
    } else notice('提交结果尚未确认。重新连接会核对原请求号。', () => submit(fields, verb, data));
  } finally {
    sending = false;
    status(meta.provider);
  }
}
function local(action, overrides = {}) {
  if (thread.read_only) return toast('旧版仅可查看。请新建对话使用当前底册。');
  return submit({ action, route: thread.ctx.route || '', ref: thread.ctx.ref || '', ...overrides });
}
function byView(id) {
  return all().find((v) => v.view_id === id);
}
function citationButton(c, i) {
  return c
    ? `<button class="cite" data-view="${esc(c.view_id)}" data-cited-turn="${i}" data-line="${c.display_ordinal}" data-page="${c.page}">查第 ${c.revision} 轮 · ${c.annual_filter ? esc(c.title) + ' · ' : ''}第 ${c.display_ordinal} 行 ↗</button>`
    : '';
}

function answer(text, i) {
  const t = thread.turns[i];
  return esc(text)
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/^#{1,5} (.+)$/gm, '<strong>$1</strong>')
    .replace(/\[E(\d+)\]/g, (m, n) => {
      const ref = t.bindings?.[n - 1],
        source = ref ? byView(ref.view_id) : null;
      if (source && source.artifact_id === ref.artifact_id)
        return `<button class="cite" data-e="${source.i}-${source.j}" title="第 ${source.revision} 轮 · ${esc(source.title)}">E${n} · 第 ${source.revision} 轮</button>`;
      if (!t.bindings && t.results[n - 1])
        return `<button class="cite" data-e="${i}-${n - 1}">E${n}</button>`;
      return '〔原依据不可用〕';
    });
}

const num = (x) => Number(x).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
function annualBands(d) {
  if (!d.bands.length) return '<small>选择有候选项目的路段，可按方向和车道查看桩号。</small>';
  const lo = Math.min(...d.bands.map((x) => x.start)),
    hi = Math.max(...d.bands.map((x) => x.end));
  const lanes = [...new Set(d.bands.map((x) => x.direction + ' ' + x.lane))].sort();
  const stake = (m) => `K${Math.floor(m / 1000)}+${String(m % 1000).padStart(3, '0')}`;
  const lines = lanes
    .map(
      (k) =>
        `<div class="lane-band"><label>${esc(k)}</label><div>${d.bands
          .filter((x) => x.direction + ' ' + x.lane === k)
          .map(
            (x) =>
              `<button class="${x.safety ? 'safety' : x.rehab ? 'repair' : ''}" style="left:${((x.start - lo) / (hi - lo)) * 100}%;width:${((x.end - x.start) / (hi - lo)) * 100}%" title="${esc(x.description)}" aria-label="查看候选 ${x.ordinal} ${esc(x.description)}" data-pos="${x.ordinal}"></button>`
          )
          .join('')}</div></div>`
    )
    .join('');
  return `<h3>预防候选桩号带</h3><div class="chainage"><div class="subhead"><small>${stake(lo)}</small><small>${stake(hi)}</small></div>${lines}</div>
 <small>仅显示候选跨度，点击色块查对应行。橙色含安全线索，蓝色为其余修复复核，绿色为其他候选。</small>`;
}
function bindAnnual(r, filters, selectedPage, mark) {
  const root = $('annual-report'),
    a = r.annual;
  let seq = 0,
    route = filters?.route || '',
    sheet = filters?.sheet || 'coverage',
    page = 1,
    month = 0;
  const uri = (method, params) =>
    `artifacts/${r.artifact_id}/${method}?` + new URLSearchParams({ view_id: r.view_id, route, ...params });
  root.innerHTML = `<div class="annual-top"><label class="stack">查看范围<select id="annual-route" aria-label="年度稿路段"><option value="">${esc(r.receipt.scope_label)} · 原稿</option>${a.routes.map((x) => `<option value="${esc(x.route_id)}">${esc(x.name)}</option>`).join('')}</select></label>
 <button class="action primary" id="bundle">${icon('download')}保存整包</button></div><div id="annual-data" aria-live="polite"></div>`;
  const data = $('annual-data'),
    saveBtn = $('bundle');
  $('annual-route').value = route;
  $('annual-route').onchange = (e) => {
    route = e.target.value;
    load(sheet);
  };
  saveBtn.onclick = async () => {
    const label = $('annual-route').selectedOptions[0].textContent;
    saveBtn.disabled = true;
    try {
      const file = await request(uri('bundle', {}));
      download(`${r.year}-${label}-年度讨论稿.zip`, file, 'application/zip');
      toast(`已生成 ${label} 的讨论稿和 ${Object.keys(a.sheets).length} 张完整分表，已请求保存。`);
    } catch (e) {
      toast(e.message);
    } finally {
      saveBtn.disabled = false;
    }
  };
  async function load(key, n = 1, m = 0, highlight = 0, focusTable = false) {
    const call = ++seq;
    sheet = key;
    page = n;
    month = m;
    data.setAttribute('aria-busy', 'true');
    saveBtn.disabled = true;
    try {
      const d = await request(uri('annual', { sheet: key, page: n, month: m }));
      if (call !== seq || !root.isConnected) return;
      if (d.sheet_hash !== a.sheet_hash || d.view_id !== r.view_id || d.route !== route || d.sheet !== sheet)
        throw Error('范围或分表版本不符，请重新打开年度稿。');
      const overview = call === 1 && !filters && mark;
      if (!thread.read_only && r.scope === thread.ctx.route) {
        activeView = {
          artifact_id: r.artifact_id,
          view_id: r.view_id,
          page: n,
          annual_filter: overview ? undefined : { sheet, route, month: m },
        };
        scope();
        save();
      }
      const { totals: t, months, paragraphs } = d.summary,
        max = Math.max(...months, 1),
        maxProjects = Math.max(...a.routes.map((x) => x.totals.projects), 1);
      const kpi = (label, value, dest) =>
        `<button data-sheet="${dest}"><span>${label}</span><b>${num(value)}</b></button>`;
      const routes = a.routes
        .map(
          (x) =>
            `<button class="route-bar" data-route="${esc(x.route_id)}" aria-pressed="${x.route_id === route}"><span>${esc(x.name)}</span><i><b style="width:${(x.totals.projects / maxProjects) * 100}%"></b></i><strong>${num(x.totals.projects)}</strong></button>`
        )
        .join('');
      const bars = months
        .map(
          (v, i) =>
            `<button aria-label="查看 ${i + 1} 月的 ${v} 个窗口" aria-pressed="${month === i + 1}" data-month="${i + 1}"><span>${v}</span><b style="height:${Math.round((60 * v) / max)}px"></b><span>${i + 1}</span></button>`
        )
        .join('');
      const pages = Math.max(1, Math.ceil(d.row_count / d.page_size)),
        first = (n - 1) * d.page_size;
      const table = `<div class="table detail-table"><table><thead><tr><th>行</th>${d.columns.map((x) => `<th>${esc(x)}</th>`).join('')}</tr></thead><tbody>${d.rows.map((row, i) => `<tr class="${first + i + 1 === highlight ? 'marked' : ''}"><td class="line">${first + i + 1}</td>${row.map((v) => `<td>${esc(typeof v === 'number' && !Number.isInteger(v) ? num(v) : v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
      data.innerHTML = `<div class="kpis">${kpi('主网格', t.grid, 'coverage')}${kpi('日常窗口', t.calendar, 'calendar')}${kpi('维修记录', t.repair_items, 'repairs')}${kpi('预防候选', t.projects, 'candidates')}${kpi('互斥备选', t.options, 'options')}${kpi('核验列入', t.selected, 'resources')}</div>
    <p class="reading">${esc(d.scope_label)} · ${num(t.repair_units)} 个单元涉及 ${num(t.repair_items)} 条维修复查记录。${esc(paragraphs.at(-1))}</p>
    <details class="basis"><summary>阅读${esc(d.scope_label)}讨论稿全文</summary>${paragraphs.map((p) => `<p>${esc(p)}</p>`).join('')}</details>
    <details class="distribution" ${!route ? 'open' : ''}><summary>原稿各路段预防候选 · 点选路段</summary>${routes}</details>
    ${annualBands(d)}
    <h3>日常窗口 · 按起始月</h3><div class="months">${bars}</div><small>单位为个，跨月不重复。点击月份查看清单。</small>
    <div class="sheet-region"><label class="stack">年度分表<select id="annual-sheet">${Object.keys(d.counts)
      .map(
        (k) =>
          `<option value="${esc(k)}" ${k === sheet ? 'selected' : ''}>${esc(a.sheets[k])}（${num(d.counts[k])}）</option>`
      )
      .join('')}</select></label>
    <div class="subhead"><b>${esc(d.name)}${m ? ' · ' + m + ' 月' : ''} · ${num(d.row_count)} 行</b>${m ? '<button class="action" id="reset-month">查看全年</button>' : ''}</div>
    ${d.rows.length ? table : '<p>这个范围没有对应记录。</p>'}
    ${pages > 1 ? `<div class="subhead"><button id="sheet-prev" ${page === 1 ? 'disabled' : ''}>上一页</button><label>第 <select aria-label="分表页码" id="sheet-page">${Array.from({ length: pages }, (_, i) => `<option ${page === i + 1 ? 'selected' : ''}>${i + 1}</option>`).join('')}</select> / ${pages} 页</label><button id="sheet-next" ${page === pages ? 'disabled' : ''}>下一页</button></div>` : ''}
    <small>保存整包包含所选路段的全年资料，不受当前页或月份限制。</small></div>`;
      const drill = (key, n, m, pos) => load(key, n, m, pos, true);
      data.querySelectorAll('[data-route]').forEach(
        (b) =>
          (b.onclick = () => {
            route = b.dataset.route;
            $('annual-route').value = route;
            load('candidates');
          })
      );
      data.querySelectorAll('[data-sheet]').forEach((b) => (b.onclick = () => drill(b.dataset.sheet)));
      data
        .querySelectorAll('[data-month]')
        .forEach((b) => (b.onclick = () => drill('calendar', 1, Number(b.dataset.month))));
      data
        .querySelectorAll('[data-pos]')
        .forEach(
          (b) =>
            (b.onclick = () =>
              drill('candidates', Math.ceil(Number(b.dataset.pos) / d.page_size), 0, Number(b.dataset.pos)))
        );
      $('annual-sheet').onchange = (e) => drill(e.target.value);
      if ($('reset-month')) $('reset-month').onclick = () => drill('calendar');
      if ($('sheet-prev')) {
        $('sheet-prev').onclick = () => drill(sheet, page - 1, month);
        $('sheet-next').onclick = () => drill(sheet, page + 1, month);
        $('sheet-page').onchange = (e) => drill(sheet, Number(e.target.value), month);
      }
      if (focusTable) data.querySelector('.sheet-region').scrollIntoView({ block: 'start' });
      if (overview) $('panel').querySelector('.overview-sheet .marked')?.scrollIntoView({ block: 'center' });
      data.querySelector('.marked')?.scrollIntoView({ block: 'center' });
      saveBtn.disabled = false;
    } catch (e) {
      if (call === seq) data.innerHTML = '<div class="note">' + esc(e.message) + '</div>';
    } finally {
      if (call === seq) data.removeAttribute('aria-busy');
    }
  }
  load(sheet, filters ? selectedPage : 1, filters?.month || 0, filters ? mark : 0, !!filters);
}

function specialistView(r, editable) {
  const receipts = r.investigations || [];
  const status = {
    ok: '已核对',
    needs_review: '待复核',
    quality_blocked: '质量隔离',
    no_data: '缺资料',
    unavailable: '未完成',
  };
  const trace = receipts.length
    ? `<details class="basis"><summary>专业核查记录 · ${r.professional.verified} 份回执${r.professional.failed ? ' · ' + r.professional.failed + ' 份未完成' : ''}</summary>
 ${receipts
   .map(
     (
       x
     ) => `<div class="receipt"><b>${esc(owners[x.role])}</b> · ${esc(meta.routes.find((a) => a.id === x.scope_ref)?.name || x.scope_ref)}
 <br>${esc(meta.tools[x.operation] || x.question || '核对需求覆盖')}　${esc(status[x.decision] || x.decision)}${x.next_owner ? ' · 交' + esc(x.next_owner) : ''}
 ${x.skill ? `<small>作业说明 ${esc(x.skill.version)} · 依据 ${esc(x.supported[0].slice(0, 12))}</small>` : ''}</div>`
   )
   .join('')}</details>`
    : '';
  const unit =
    editable &&
    r.ref &&
    !r.batch &&
    [
      'detail',
      'methods',
      ...Object.keys(meta.capabilities).filter((k) => meta.capabilities[k].unit),
    ].includes(r.tool);
  const links = unit
    ? '<div class="actions">' +
      Object.entries({
        trace_source: '查原表',
        assess_need: '分析需求',
        check_counterevidence: '查病因与反证',
        compare_methods: '工法矩阵',
        check_cost: '核费用',
        find_cases: '历史案例',
      })
        .filter(([k]) => k !== r.tool)
        .map(([k, label]) => `<button data-prof="${k}">${label}</button>`)
        .join('') +
      '</div>'
    : '';
  let rules = '';
  if (r.tool === 'compare_methods' && r.rows.some((x) => x.checks)) {
    const state = {
      certain_trigger: '障碍',
      certain_pass: '预筛通过',
      rule_conflict: '冲突',
      insufficient_data: '信息不足',
      boundary_uncertain: '边界待核',
    };
    rules = `<details class="basis"><summary>逐项规则核验</summary>${r.rows.map((x) => `<h4>${esc(x.cells[0])} · ${esc(x.screen.screen)}</h4>${x.checks.map((q) => `<p>${esc(q.standard_code)}　${esc(q.clause)} · ${esc(state[q.verdict] || q.verdict)}<br>${esc(q.source_locator)}</p>`).join('')}`).join('')}</details>`;
  }
  let register = '';
  if (r.register_meta) {
    const m = r.register_meta,
      delta = m.delta;
    register = `<div class="version-box"><b>项目库 · ${esc(m.version.slice(0, 10))}</b>
   <small>在审 ${m.active} 项 · 唯一需求 ${m.needs} 个 · 成员摘要 ${esc(m.membership.slice(0, 10))}</small>
   ${delta ? `<p>${esc(delta.change.reason)}<br>本次涉及 ${delta.before.length} 个项目，调整后为 ${delta.after.length} 个。需交${esc(owners[delta.next_role])}复核。</p><button class="action" id="prev-register">查看变更前版本</button>` : ''}</div>
   ${editable && r.rows.length ? '<div id="register-controls"></div>' : ''}`;
  }
  return links + register + rules + trace;
}
function bindRegister(r) {
  const m = r.register_meta,
    area = $('register-controls');
  if ($('prev-register'))
    $('prev-register').onclick = () => {
      const before = all().find((a) => a.artifact_id === m.parent);
      if (before) showResult(before.i, before.j);
    };
  if (!area) return;
  const ordinal = (n) => (r.page - 1) * r.page_size + n + 1;
  area.innerHTML = `<h3>试做一项变更</h3>
 <label class="stack">在本页选择项目<select id="edit-project">${r.rows.map((p, n) => `<option value="${n}" ${m.delta?.after.includes(p.project) ? 'selected' : ''}>${ordinal(n)} · ${esc(p.cells[0])} · ${esc(p.cells[1])}</option>`).join('')}</select></label>
 <label class="field">变更方式<select id="edit-action"></select></label><div id="edit-extra"></div>
 <label class="stack">变更原因<input id="edit-reason" maxlength="240" placeholder="例如，核查相邻区间是否可共用前置工序"></label>
 <button class="action primary" id="preview-edit">生成变更副本</button>`;
  const item = $('edit-project'),
    op = $('edit-action'),
    extra = $('edit-extra'),
    reason = $('edit-reason');
  const current = () => r.rows[Number(item.value)];
  const group = () => m.merge_groups.find((g) => g.project_ids.includes(current().project));
  function fields() {
    const select = (label, entries) =>
      `<label class="stack">${label}<select id="edit-value">${entries.map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join('')}</select></label>`;
    const names = {
      new_measurement: '新测值',
      cause: '病因变化',
      method: '工法变化',
      price: '价格变化',
      quantity: '数量变化',
      budget: '预算变化',
      window: '窗口变化',
      unchanged: '未改变判断',
    };
    extra.innerHTML =
      op.value === 'move'
        ? select(
            '拟调整至',
            m.years.map((y) => [y, y + ' 年'])
          )
        : op.value === 'carry'
          ? `<small>模拟由 ${m.years[0] - 1} 年结转，尚需核实上年执行情况。</small>`
          : op.value === 'method'
            ? select('拟议工法', Object.entries(current().methods))
            : op.value === 'resurvey'
              ? select('补查发现', Object.entries(names))
              : op.value === 'merge'
                ? `<div class="note">一并选择同车道相邻组 ${esc(current().cells[4])} 的 ${group().project_ids.length} 个项目，共 ${group().lane_m} 车道米。只试验项目边界，不认定为同一合同。</div>`
                : '';
  }
  function actions() {
    const p = current(),
      choices =
        p.status === 'withdrawn'
          ? { add: '恢复已退出项目' }
          : {
              ...(Number(p.cells[3]) > 1
                ? { split: '按原始需求拆分' }
                : group()
                  ? { merge: '合并相邻组' }
                  : {}),
              move: '调整建议年',
              carry: '模拟上年结转',
              ...(Object.keys(p.methods).length ? { method: '变更拟议工法' } : {}),
              resurvey: '补查后转办',
              withdraw: '退出并保留需求',
            };
    op.innerHTML = Object.entries(choices)
      .map(([k, v]) => `<option value="${k}">${v}</option>`)
      .join('');
    fields();
  }
  item.onchange = actions;
  op.onchange = fields;
  actions();
  $('preview-edit').onclick = () => {
    if (!reason.value.trim()) {
      reason.focus();
      return toast('请写明变更原因，便于回查。');
    }
    const edit = {
      parent: r.artifact_id,
      version: m.version,
      operation: op.value,
      reason: reason.value.trim(),
      projects: op.value === 'merge' ? group().project_ids : [current().project],
    };
    const val = $('edit-value')?.value;
    if (op.value === 'method') edit.method = val;
    if (op.value === 'move') edit.year = Number(val);
    if (op.value === 'carry') edit.year = m.years[0] - 1;
    if (op.value === 'resurvey') edit.finding = val;
    submit({ action: 'register_edit', route: r.scope, register_edit: edit });
  };
}

function evidencePanel(r) {
  if (!r.evidence) return '<div class="note">旧表保留展示内容，缺少新版核验记录。</div>';
  const e = r.evidence,
    p = r.population;
  const items = p
    ? r.rows
        .map((row) => {
          const m = row.metrics;
          return `<li><b>${esc(row.cells[0])}</b>　命中 ${m.matched_units}，展示 ${m.examples}，分母涉及 ${m.denominator_units} 个单元，指标缺测 ${m.missing}，仅 PCI ${m.pci_only}，排除 ${m.excluded}${row.tied ? ' · 并列' : ''}</li>`;
        })
        .join('')
    : '';
  return `<details class="basis"><summary>计算口径与依据 · ${esc(e.label)}</summary>
 <p>${esc(r.receipt.scope_label)} · ${esc(e.limit)}</p>
 ${p ? `<p>指标按${esc(p.unit)}计，分母为${esc(p.denominator)}。纳入 ${p.analyzable_units.toLocaleString()} 个单元，排除 ${p.excluded} 个。${p.measure === 'units' ? '按原始整数对比较。' : '原始区间求并集后按米比较。'}</p><ul>${items}</ul>` : ''}
 <p>原资料实际可用日${esc(e.available_on || '待核')}。${e.source_kind === 'model_prediction' ? '只显示预测，不能回填实测。' : ''}</p>
 <small>依据编号 ${esc(e.evidence_id.slice(0, 12))} · 版本 ${esc(e.plan)}</small></details>`;
}
function render(roll = true) {
  $('stage').classList.toggle('start', !thread.turns.length);
  $('chat').innerHTML = thread.turns
    .map((t, i) => {
      const latest = i === thread.turns.length - 1,
        pending = running() && latest,
        wait = latest && thread.pending && !thread.read_only;
      const details = t.steps
        .map(
          (s) =>
            '<li>' +
            esc(s.text) +
            (s.card
              ? '<details><summary>脱敏任务与回执</summary><pre>' +
                esc(JSON.stringify(s.card, null, 2)) +
                '</pre></details>'
              : '') +
            '</li>'
        )
        .join('');
      const buttons = t.results
        .map(
          (r, j) =>
            `<button data-e="${i}-${j}"><b>E${j + 1}</b>${esc(tableLabel(r))} ${icon('external')}</button>`
        )
        .join('');
      const visible = t.composed
        ? []
        : t.results.filter(
            (r) => t.local || t.withheld || t.pause || ['trial', 'detail', 'methods'].includes(r.tool)
          );
      return (
        `<section class="turn"><div class="user">${esc(t.question)}</div><div class="who"><i><svg><use href="#brand"/></svg></i>养护助手 <span>${thread.legacy ? '旧版记录' : '第 ' + t.revision + ' 轮 · ' + (t.local || !t.steps.some((s) => s.card) ? '本地核查' : '模型辅助')}${t.style ? ' · ' + esc(styles[t.style]) : ''}</span></div>` +
        (details
          ? `<details class="${pending ? 'pending' : ''}" ${pending ? 'open' : ''}><summary>${pending ? esc(t.steps.at(-1).text) : '查看执行过程 · ' + t.steps.length + ' 步'}</summary><ol>${details}</ol></details>`
          : pending
            ? '<div class="muted">已接收，正在核对…</div>'
            : '') +
        (t.usage
          ? '<div class="usage">本轮调用 ' +
            t.usage.tools +
            ' 项工具 · ' +
            t.usage.requests +
            ' 次模型请求' +
            (t.gaps?.length ? ' · 有待补项' : '') +
            '</div>'
          : '') +
        (t.answer ? '<div class="answer">' + answer(t.answer, i) + '</div>' : '') +
        (thread.legacy ? '' : citationButton(t.citation, i)) +
        (t.checks?.some((c) => !c.verified)
          ? '<div class="note">已拦截无依据的比较，按原始回执核对。' +
            esc(
              t.checks
                .map(
                  (c) =>
                    ({
                      reversed_relation: '比较方向不符',
                      unknown_row: '分组行无效',
                      incompatible_measure: '指标或分母不同',
                      insufficient_coverage: '区间不完整',
                      unknown_reference: '原表无法绑定',
                    })[c.error] || ''
                )
                .filter(Boolean)
                .join('、')
            ) +
            '</div>'
          : '') +
        visible.map((r) => '<div class="answer">' + esc(r.answer) + '</div>').join('') +
        (buttons ? '<div class="artifacts">' + buttons + '</div>' : '') +
        (t.pause ? '<div class="pause">' + esc(t.pause) + '</div>' : '') +
        (wait
          ? '<div class="actions">' +
            thread.pending.choices
              .map((c) => `<button data-choose="${esc(c.id)}">${esc(c.name)}</button>`)
              .join('') +
            '<button id="cancel-wait">取消本轮</button></div>'
          : '') +
        (!pending && t.answer
          ? `<div class="actions"><button data-save="${i}">保存成稿</button><button data-copy="${i}">复制答复</button></div>`
          : '') +
        '</section>'
      );
    })
    .join('');
  $('count').textContent = all().length;
  if (roll) $('timeline').scrollTop = $('timeline').scrollHeight;
}
function updateDraft() {
  const input = $('question'),
    q = input.value.trim();
  prepared = '';
  clearTimeout(delay);
  input.style.height = 'auto';
  input.style.height = Math.min(154, input.scrollHeight) + 'px';
  $('preview').hidden = !q && !previewOpen;
  $('preview').textContent = q ? '正在本机检查…' : '请只输入脱敏任务，不要粘贴单位、人名、原表或条文原文。';
  $('preview').className = '';
  status(meta.provider);
  if (!q) return;
  delay = setTimeout(async () => {
    try {
      const d = await request('preview', { plan: meta.plan, question: q });
      if (input.value.trim() !== q) return;
      prepared = d.text || '';
      $('preview').textContent = prepared
        ? (openModel() && !d.local ? '模型可见预览 · ' : '仅在本机处理 · ') + prepared
        : d.message;
      $('preview').className = prepared ? '' : 'warn';
      status(meta.provider);
    } catch {
      notice('暂时无法连接本机服务。', updateDraft);
    }
  }, 130);
}
function setDraft(q) {
  $('question').value = q;
  updateDraft();
  $('question').focus();
}
function panel(title, html, back = true) {
  ++tableOpening;
  $('back').onclick = files;
  $('panelTitle').textContent = title;
  $('back').hidden = !back;
  $('panel').innerHTML = html;
  $('panel').scrollTop = 0;
  $('drawer').hidden = false;
  if (small()) document.body.classList.add('fold');
}

function scenarioView(s, editable) {
  const yuan = (x) =>
    x == null
      ? '待核'
      : Number(x).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' 元';
  const metrics = {
    total_yuan: '假设总池',
    available_yuan: '净预防额度',
    engineering_yuan: '工程占用',
    enhanced_yuan: '加强日常',
    remaining_yuan: '账面余量',
    complete_remaining_yuan: '完整方案余额',
  };
  const ledger = s.receipt.ledgers[s.pool],
    f = ledger.funding,
    options = all().filter((r) => r.tool === 'scenario' && r.artifact_id !== s.id && r.scope === s.scope);
  const states = s.projects
    .map(
      (p) => `<div class="project-slot"><h4>${esc(p.name)} · ${esc(p.status)}<span>${esc(p.role)}</span></h4>
    <div>${esc(p.gaps.join('、') || '按本例条件试排')} · 假设总价 ${yuan(p.cost)}</div>
    ${p.attempts.map((a) => `<div class="attempt ${a.issues.length ? 'miss' : ''}"><span>${esc(a.start.slice(5))} 至 ${esc(a.end.slice(5))}</span><span>${esc(a.issues.join('、') || (p.occupied ? '有条件占用' : '仅初选，未占用'))}</span></div>`).join('') || '<p>无已占用窗口</p>'}
    ${p.recheck ? `<small>加强日常 ${yuan(p.enhanced)} · ${esc(p.recheck)} 复查</small>` : ''}</div>`
    )
    .join('');
  const total = Object.entries(metrics)
    .map(
      ([k, l]) =>
        `<div><span>${l}</span><b class="${Number(s.account[k]) < 0 ? 'negative' : ''}">${yuan(s.account[k])}</b></div>`
    )
    .join('');
  const change = s.changes
    .map((v) => esc(v.field + (v.unit ? ' ' + yuan(v.before) + ' → ' + yuan(v.after) : '')))
    .join('、');
  return `<section class="scenario"><div class="subhead"><strong>假设情景 · 第 ${s.revision} 轮</strong><small>未发布</small></div>
    <p>${s.parent_revision ? '沿用第 ' + s.parent_revision + ' 轮' : '基于登记稿的控制样例'} · ${change}。其余条件沿用${s.parent_revision ? '父版' : '样例'}。</p>
    <div class="ledger">${total}</div>
    <details class="basis"><summary>查看总池扣项与重算范围</summary><p>扣检查 ${yuan(f.inspection_yuan)}、基础日常 ${yuan(f.routine_yuan)}、预留 ${yuan(f.reserved_yuan)}、未重列承诺 ${yuan(f.committed_net_yuan)}。</p>
    <p>本例同级按费用由低至高，重核 ${s.impact.affected.length} 个项目。${s.impact.verified ? '与完整试排一致。' : '使用完整试排结果。'}金额和窗口均为假设。</p></details>
    ${states}
    ${options.length ? `<label class="field">对比另一版<select id="against">${options.map((r) => `<option value="${esc(r.artifact_id)}" ${r.artifact_id === s.parent ? 'selected' : ''}>第 ${r.revision} 轮 · ${esc(r.title)}</option>`).join('')}</select></label><div id="diff" aria-live="polite"></div>` : ''}
    ${
      editable
        ? `<h3>沿用条件另试一版</h3>
    <div class="actions"><button data-change="shift">乙往后挪</button><button data-change="conflict">都按首选窗口</button><button data-change="remove_engineer">拿掉乙的工程师回执</button></div>
    <label class="field">假设总池（元）<input id="new-total" type="number" step="0.01" min="0" max="100000000000" value="${esc(s.account.total_yuan)}"></label>
    <div class="actions"><button id="set-total">按新总额试排</button><button id="scenario-back">回到原稿</button></div>
    <details class="basis"><summary>登记补查发现</summary><label class="field">候选<select id="review-target"><option>甲</option><option>乙</option></select></label>
    <label class="field">变化项目<select id="review-finding">${Object.entries({
      cause: '病因',
      new_measurement: '实测值',
      method: '工法',
      quantity: '数量',
      price: '价格',
      budget: '预算依据',
      window: '施工窗口',
      unchanged: '无变化',
    })
      .map(([k, v]) => `<option value="${k}">${v}</option>`)
      .join('')}</select></label>
    <button class="action" id="set-finding">核对复核去向</button></details>`
        : ''
    }
    <button class="action" id="receipt-json">保存完整假设回执</button>
    </section>`;
}
function bindScenario(r) {
  const s = r.scenario;
  const fork = (patch) =>
    local('scenario', { route: r.scope, ref: '', scenario: { parent_scenario_ref: s.id, changes: [patch] } });
  const target = $('diff');
  async function compareVersions() {
    const against = $('against').value;
    try {
      const d = await request('scenarios/' + s.id + '/diff?against=' + against);
      if (!target.isConnected || against !== $('against').value) return;
      const amount = (k) =>
        d.amounts[k] == null
          ? '待核'
          : Number(d.amounts[k]).toLocaleString('zh-CN', {
              signDisplay: 'exceptZero',
              maximumFractionDigits: 2,
            }) + ' 元';
      target.textContent =
        '本版减第 ' +
        d.revisions[0] +
        ' 轮。净额 ' +
        amount('available_yuan') +
        '，工程 ' +
        amount('engineering_yuan') +
        '，加强日常 ' +
        amount('enhanced_yuan') +
        '，余量 ' +
        amount('remaining_yuan') +
        '。' +
        d.projects.map((p) => p.name + ' ' + p.before.status + ' → ' + p.after.status + '。').join('');
    } catch (e) {
      target.textContent = e.message;
    }
  }
  if (target) {
    $('against').onchange = compareVersions;
    compareVersions();
  }
  $('receipt-json').onclick = () =>
    download('假设试排-第' + s.revision + '轮.json', JSON.stringify(s, null, 2), 'application/json');
  if (!$('scenario-back')) return;
  $('panel')
    .querySelectorAll('[data-change]')
    .forEach((b) => (b.onclick = () => fork({ kind: b.dataset.change })));
  $('scenario-back').onclick = () => local('baseline', { route: r.scope, ref: '' });
  $('set-finding').onclick = () =>
    fork({ kind: 'finding', project: $('review-target').value, value: $('review-finding').value });
  $('set-total').onclick = () => {
    const field = $('new-total');
    if (!field.value || !field.checkValidity() || !/^\d+(\.\d{1,2})?$/.test(field.value))
      return toast('请填写非负总额，单位为元，精确到分。');
    fork({ kind: 'set_pool_total', pool_ref: 'example-1', unit: 'CNY', value: field.value });
  };
}

function files() {
  panel(
    '本次对话的成果',
    all()
      .reverse()
      .map(
        (r) =>
          `<button class="choice" data-e="${r.i}-${r.j}">${icon('note')}<span class="result-title">${r.revision ? '第 ' + r.revision + ' 轮 · ' : ''}${esc(tableLabel(r))}</span><span>${lengthOf(r)} 行</span></button>`
      )
      .join('') || '<p>查到的清单、统计表、复核依据和情景试算将出现在这里。</p>',
    false
  );
}
async function readTable(source, page = 1, full = false) {
  if (thread.legacy)
    return {
      ...source,
      page,
      rows: full ? source.rows : source.rows.slice((page - 1) * 12, page * 12),
      row_count: source.rows.length,
      page_size: 12,
      plan: thread.ctx.plan,
      cutoff: thread.binding.cutoff,
      year: thread.binding.year,
    };
  return request(`artifacts/${source.artifact_id}?view_id=${source.view_id}&page=${page}&full=${full}`);
}
let tableOpening = 0;
async function showResult(i, j, page = 1, highlight = 0, filters) {
  const source = thread.turns[i]?.results[j],
    current = thread,
    ticket = ++tableOpening;
  if (!source) return;
  let r;
  try {
    r = await readTable(source, filters ? 1 : page);
  } catch (e) {
    if (ticket !== tableOpening || current !== thread) return;
    return panel('成果暂不可用', '<p class="warn">' + esc(e.message) + '</p>');
  }
  if (ticket !== tableOpening || current !== thread) return;
  const selectable = !thread.read_only,
    size = r.page_size,
    start = ((filters ? 1 : page) - 1) * size;
  const pointer = { artifact_id: r.artifact_id, view_id: r.view_id, page };
  if (selectable && r.row_count && r.scope === thread.ctx.route && !r.annual) {
    activeView = pointer;
    scope();
    save();
  }
  const table = r.rows.length
    ? '<div class="table"><table><thead><tr><th>行</th>' +
      r.columns.map((v) => '<th>' + esc(v) + '</th>').join('') +
      '</tr></thead><tbody>' +
      r.rows
        .map((row, n) => {
          const index = start + n + 1,
            link = selectable && (row.ref || row.route || row.examples?.length);
          return (
            `<tr ${link ? `data-row="${n}"` : ''} class="${link ? 'link' : ''} ${!filters && index === highlight ? 'marked' : ''}"><td class="line">${index}</td>` +
            row.cells
              .map(
                (v, k) =>
                  (/^-?[0-9,.]+%?$/.test(v) ? '<td class="numeric">' : '<td>') +
                  (k === 0 && link ? '<button>' + esc(v) + ' ↗</button>' : esc(v)) +
                  '</td>'
              )
              .join('') +
            '</tr>'
          );
        })
        .join('') +
      '</tbody></table></div>'
    : '';
  const labels = [
    r.batch ? '本机暂存 · 未入库' : r.kind === 'hypothesis_only' ? '变更假设 · 未发布' : '研究草案',
    '数据截至 ' + (r.cutoff || '旧版未记录'),
  ];
  panel(
    `核查成果 · ${r.revision ? '第 ' + r.revision + ' 轮 · ' : ''}E${Number(j) + 1}`,
    '<small>' +
      esc(labels.join(' · ')) +
      '</small><h2>' +
      esc(r.title) +
      '</h2>' +
      (r.annual ? '<div id="annual-report"></div>' : '<p>' + esc(r.answer) + '</p>') +
      (r.note ? '<div class="note">' + esc(r.note) + '</div>' : '') +
      evidencePanel(r) +
      specialistView(r, selectable) +
      (r.scenario ? scenarioView(r.scenario, selectable) : '') +
      (selectable && r.tool === 'query' && r.population
        ? '<div class="actions"><button id="sort-ratio" ' +
          (r.operation.sort === 'ratio' ? 'disabled' : '') +
          '>按占比排序</button><button id="sort-count" ' +
          (r.operation.sort === 'count' ? 'disabled' : '') +
          '>' +
          (r.population.measure === 'units' ? '按数量排序' : '按长度排序') +
          '</button><button id="units">' +
          (r.population.measure === 'units' ? '换成车道公里' : '换成单元数') +
          '</button><button id="brief">两句话汇报</button></div>'
        : '') +
      (selectable && r.tool === 'trial' && r.row_count
        ? '<div>假设总预算　<input id="money" type="number" min="0" max="100000000000" aria-label="假设总预算" placeholder="输入金额"> 元 <button class="action" id="recalc">重新试算</button></div>'
        : '') +
      (r.annual
        ? `<details class="overview-sheet" ${highlight && !filters ? 'open' : ''}><summary>查原稿路段总表与 CSV</summary>`
        : '') +
      (r.row_count
        ? `<div class="subhead"><span>${r.annual ? '原稿总览 · ' : ''}共 ${r.row_count} 行${!selectable ? '' : r.tool === 'query' ? ' · 点分组看样本' : r.rows[0]?.ref ? ' · 点位置查依据' : r.rows[0]?.route ? ' · 点路段查线索' : ''}</span><button id="csv">${icon('download')}保存 CSV</button></div>`
        : '') +
      table +
      (r.row_count > size
        ? `<div class="subhead"><button id="prev" ${page === 1 ? 'disabled' : ''}>上一页</button><span>第 ${page} / ${Math.ceil(r.row_count / size)} 页</span><button id="next" ${page * size >= r.row_count ? 'disabled' : ''}>下一页</button></div>`
        : '') +
      (r.annual ? '</details>' : '') +
      (r.sources.length
        ? '<h3>来源与定位</h3>' + r.sources.map((s) => '<span class="source">' + esc(s) + '</span>').join('')
        : '') +
      (selectable && r.tool === 'detail' && r.signals.includes('has_candidate')
        ? '<div class="actions"><button id="methods">核查该处备选工法与费用</button></div>'
        : '') +
      '<h3>数据版本</h3><small>' +
      esc(r.year || '旧版') +
      ' 年度草案 · ' +
      esc(r.plan) +
      '</small>'
  );
  if (r.scenario) bindScenario(r);
  if (r.annual) bindAnnual(r, filters, page, highlight);
  if (r.register_meta && selectable) bindRegister(r);
  $('panel')
    .querySelectorAll('[data-prof]')
    .forEach((b) => (b.onclick = () => local(b.dataset.prof, { ref: r.ref, route: r.scope })));
  if ($('csv'))
    $('csv').onclick = async () => {
      try {
        if (thread.legacy) csv(await readTable(source, 1, true));
        else
          download(
            tableLabel(source) + '.csv',
            await request('artifacts/' + source.artifact_id + '/csv?view_id=' + source.view_id),
            'text/csv;charset=utf-8'
          );
        toast('已生成 ' + lengthOf(source) + ' 行 CSV，已请求浏览器保存。');
      } catch (e) {
        toast(e.message);
      }
    };
  if ($('prev')) {
    $('prev').onclick = () => showResult(i, j, page - 1);
    $('next').onclick = () => showResult(i, j, page + 1);
  }
  if ($('sort-count'))
    for (const key of ['count', 'ratio'])
      $('sort-' + key).onclick = () =>
        submit({
          text: key === 'count' ? '按数量排序' : '按占比排序',
          route: r.scope,
          ref: '',
          selection: pointer,
        });
  if ($('units'))
    $('units').onclick = () =>
      submit({ text: $('units').textContent, route: r.scope, ref: '', selection: pointer });
  if ($('brief'))
    $('brief').onclick = () => {
      if (innerWidth <= 1150) $('drawer').hidden = true;
      submit({ text: '把这张表改写成两句话', route: r.scope, ref: '', selection: pointer });
    };
  if ($('methods')) $('methods').onclick = () => local('methods', { route: r.scope, ref: r.ref });
  if ($('recalc'))
    $('recalc').onclick = () => {
      const b = $('money').valueAsNumber;
      if (!Number.isFinite(b) || b < 0 || b > 1e11 || Number(b.toFixed(2)) !== b)
        return toast('请填写非负金额，最多保留两位小数。');
      local('trial', { route: r.scope, budget: b, ref: '' });
    };
  if (r.parent_view_id) {
    const parent = byView(r.parent_view_id);
    if (parent) $('back').onclick = () => showResult(parent.i, parent.j);
  }
  $('panel')
    .querySelectorAll('[data-row]')
    .forEach(
      (el) =>
        (el.onclick = () => {
          const index = Number(el.dataset.row),
            row = r.rows[index];
          const selection = { ...pointer, display_ordinal: start + index + 1 };
          if (row.examples?.length) return local('samples', { route: r.scope, ref: '', selection });
          if (row.ref) return local('detail', { route: r.scope, ref: '', selection });
          if (row.route) return local('safety', { route: row.route, ref: '' });
        })
    );
  if (highlight && !filters) $('panel').querySelector('.marked')?.scrollIntoView({ block: 'center' });
}
function download(name, data, type) {
  const url = URL.createObjectURL(
      new Blob([data], {
        type,
      })
    ),
    a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

function csv(r) {
  const quote = (x) =>
    '"' +
    String(x ?? '')
      .replace(/^\s*[=+@-](?!\d)/, "'$&")
      .replaceAll('"', '""') +
    '"';
  const rows = [
    ['行', ...r.columns, '数据截止', '版本', '范围', '口径', '类别', '状态', '依据编号', '行键', '假设情景'],
    ...r.rows.map((x, k) => [
      k + 1,
      ...x.cells,
      r.cutoff || '旧版未记录',
      r.plan,
      r.receipt?.scope_label || r.scope || '全路网',
      r.note,
      r.evidence?.label,
      r.receipt?.status,
      r.evidence?.evidence_id,
      x.row_key,
      r.scenario_id,
    ]),
  ];
  download(
    tableLabel(r) + '.csv',
    '\ufeff' + rows.map((line) => line.map(quote).join(',')).join('\r\n'),
    'text/csv;charset=utf-8'
  );
}
async function exportChat(ts) {
  if (!ts.length) return toast('对话中还没有成果');
  const source = thread,
    b = thread.binding,
    parts = [];
  if (!thread.legacy) {
    try {
      const revision = ts === thread.turns ? '' : '?revision=' + ts[0].revision;
      const payload = await request('tasks/' + source.task_id + '/markdown' + revision);
      download('养护研判-' + b.year + '.md', payload, 'text/markdown;charset=utf-8');
      toast('已生成工作记录和依据索引，已请求浏览器保存。');
    } catch (e) {
      toast(e.message);
    }
    return;
  }
  for (const t of ts) {
    const text = ['## ' + t.question, t.answer || t.pause || ''];
    for (const [n, ref] of (t.bindings || []).entries()) {
      const table = byView(ref.view_id);
      if (!table || table.artifact_id !== ref.artifact_id) {
        text.push('原依据不可用。');
        continue;
      }
      text.push(
        '[E' +
          (n + 1) +
          '] 第 ' +
          ref.revision +
          ' 轮《' +
          ref.title +
          '》，截至 ' +
          ref.cutoff +
          '，范围 ' +
          (table.receipt?.scope_label || '待核') +
          '，依据 ' +
          ref.evidence_id +
          '，主张 ' +
          ref.claim_id +
          '。'
      );
    }
    if (t.citation)
      text.push(
        `依据为第 ${t.citation.revision} 轮《${t.citation.title}》第 ${t.citation.display_ordinal} 行，视图 ${t.citation.view_id}。`
      );
    for (const [j, r] of t.results.entries()) {
      if (source !== thread) return;
      text.push(`### [E${j + 1}] ${tableLabel(r)}`, r.answer, r.note, ...r.sources);
      if (lengthOf(r) > 35) text.push(`完整清单有 ${lengthOf(r)} 行，可在成果区另存 CSV。`);
      else if (lengthOf(r)) {
        try {
          const table = await readTable(r, 1, true);
          text.push(
            [table.columns, table.columns.map(() => '---'), ...table.rows.map((x) => x.cells)]
              .map((row) => '| ' + row.map((v) => String(v).replaceAll('|', '／')).join(' | ') + ' |')
              .join('\n')
          );
        } catch {
          text.push('原表无法恢复，请检查版本与摘要。');
        }
      }
    }
    parts.push(text.filter(Boolean).join('\n\n'));
  }
  if (source !== thread) return;
  download(
    '养护研判-' + (b.year || '旧版') + '.md',
    `# 养护研判工作记录\n\n研究草案，未经签认。数据截至 ${b.cutoff || '旧版未记录'}，版本 ${b.plan}。\n\n` +
      parts.join('\n\n'),
    'text/markdown;charset=utf-8'
  );
}
async function send() {
  if (sending) return;
  if (running() || thread.pending) {
    if ($('question').value.trim()) return amend();
    return submit({}, 'cancel');
  }
  if (!prepared || $('send').disabled) return;
  await submit({
    text: $('question').value.trim(),
    preview: prepared,
    route: thread.ctx.route || '',
    ref: thread.ctx.ref || '',
    selection: activeView || null,
  });
}
$('chat').onclick = async (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  const { choose, save, copy, view, line, page } = b.dataset;
  if (choose && thread.pending)
    return submit({ question_id: thread.pending.question_id, choice: choose }, 'resume');
  if (b.id === 'cancel-wait') return submit({}, 'cancel');
  if (save != null) return exportChat([thread.turns[save]]);
  if (view) {
    const target = byView(view);
    if (target)
      return showResult(
        target.i,
        target.j,
        Number(page),
        Number(line),
        thread.turns[b.dataset.citedTurn].citation.annual_filter
      );
  }
  if (copy != null) {
    try {
      await navigator.clipboard.writeText(thread.turns[copy].answer);
      toast('已复制答复');
    } catch {
      toast('请选中文字复制');
    }
  }
};
document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-e]');
  if (b) showResult(...b.dataset.e.split('-').map(Number));
});
$('network').onclick = () => local('overview', { route: '', ref: '' });
function queryPanel() {
  panel(
    '交叉筛选与分组核算',
    `<p>勾选需要同时满足的条件。分母为各组可分析单元，完整统计与展示样本分开。</p>
 <fieldset><legend>同时满足</legend>${Object.entries({
   safety: '历史安全线索',
   projects: '预防养护候选',
   repair: '局部维修复查',
   decline: '衰减复核',
   rehab: '修复复核',
   pci_only: '仅 PCI',
 })
   .map(
     ([k, v]) =>
       `<label><input type="checkbox" value="${k}" ${['safety', 'projects'].includes(k) ? 'checked' : ''}>${v}</label>`
   )
   .join('')}</fieldset>
 <label class="field">分组方式<select id="group"><option value="route">管养路段</option><option value="direction">方向</option><option value="lane">车道</option><option value="network">所选范围合计</option></select></label>
 <label class="field">度量口径<select id="measure"><option value="units">单元数</option><option value="lane_km">车道公里</option><option value="direction_km">方向公里</option></select></label>
 <label class="field">排序方式<select id="sort"><option value="ratio">占比从高到低</option><option value="count">数量从高到低</option></select></label>
 <button class="action" id="query-run">生成分组表</button>`
  );
  $('back').onclick = tools;
  $('query-run').onclick = () =>
    local('query', {
      ref: '',
      query: {
        tool: 'query',
        filters: [...$('panel').querySelectorAll('input:checked')].map((b) => b.value),
        group: $('group').value,
        sort: $('sort').value,
        measure: $('measure').value,
      },
    });
}

const owners = { A1: '资料与证据', A2: '诊断与工法', A3: '投资与比选', A4: '项目库与年度计划' };
function tools() {
  const button = (k) => {
    const tool = meta.capabilities[k],
      need = tool.unit && !thread.ctx.ref;
    return `<button class="choice" data-tool="${esc(k)}" ${need ? 'disabled' : ''}>${icon(k === 'query' ? 'chart' : tool.unit ? 'pin' : 'layers')}${esc(meta.tools[k])}<span>${need ? '先选单元' : '↗'}</span></button>`;
  };
  const groups = Object.entries(owners)
    .map(
      ([role, title]) =>
        `<h3>${esc(title)}</h3>` +
        Object.keys(meta.tools)
          .filter((k) => meta.capabilities[k].role === role && !['query', 'assemble_draft'].includes(k))
          .map(button)
          .join('')
    )
    .join('');
  panel(
    '本地养护工具',
    '<p>按当前范围读取已登记资料。要核查一个位置，可先点候选或病害清单中的一行。</p>' +
      button('query') +
      button('assemble_draft') +
      (meta.demo.length
        ? '<button class="choice" id="start-scenario">' +
          icon('branch') +
          '新博两处候选 · 假设试排<span>↗</span></button>'
        : '') +
      '<button class="choice" id="intake-link">' +
      icon('plus') +
      '新资料预检<span>↗</span></button>' +
      groups,
    false
  );
  if ($('start-scenario'))
    $('start-scenario').onclick = () =>
      local('scenario', { ref: '', scenario: { changes: [{ kind: 'conflict' }] } });
  $('intake-link').onclick = showIntake;
  $('panel')
    .querySelectorAll('[data-tool]')
    .forEach(
      (b) =>
        (b.onclick = () =>
          b.dataset.tool === 'query'
            ? queryPanel()
            : local(b.dataset.tool, { ref: meta.capabilities[b.dataset.tool].unit ? thread.ctx.ref : '' }))
    );
}
function showIntake() {
  const headers = meta.intake_headers;
  panel(
    '新资料预检',
    `<h2>核对检测资料与现有底册</h2><p>文件只暂存在本机会话，逐行核查区间、指标口径、单位、重复项和入档日期。字段匹配后仍需人工复核，不会写入正式资料。</p>
 <button class="action" id="template">${icon('download')}下载 CSV 空表</button>
 <details class="basis"><summary>表头与填表说明</summary><p>${esc(headers.join('、'))}。</p>
 <p>管养路段使用底册全名，例如“云罗 G2518”。方向写上行或下行，车道写字母，桩号如 K315+100。指标填写标准 PCI、RQI、RDI、PBI、SRI、PQI 或 PWI，单位为分。入档日期按年-月-日填写，未知留空。</p></details>
 <p>单表 XLSX 或 UTF-8 CSV，每批至多 4 MB、5,000 条。将按当前范围核对，范围外数据单列待核。</p>
 <input type="file" id="batch-file" aria-label="选择待预检文件" accept=".csv,.xlsx">
 <p id="batch-info" role="status"></p><button class="action primary" id="inspect-batch" disabled>在本机预检</button>`,
    false
  );
  const file = $('batch-file'),
    send = $('inspect-batch'),
    info = $('batch-info');
  $('template').onclick = () =>
    download('养护检测资料预检模板.csv', '\ufeff' + headers.join(',') + '\r\n', 'text/csv;charset=utf-8');
  file.onchange = () => {
    const f = file.files[0];
    send.disabled = !f || f.size > 4000000 || !f.size || !/\.(csv|xlsx)$/i.test(f.name);
    info.textContent = send.disabled
      ? '请选取 4 MB 以内的有效 CSV 或 XLSX 文件。'
      : `${f.name} · ${Math.ceil(f.size / 1024)} KB`;
  };
  send.onclick = () => {
    const f = file.files[0],
      reader = new FileReader();
    send.disabled = true;
    reader.onerror = () => {
      info.textContent = '无法读取所选文件，请重选。';
      send.disabled = false;
    };
    reader.onload = () => {
      if (!file.isConnected || file.files[0] !== f) return;
      submit({
        action: 'intake',
        route: thread.ctx.route || '',
        intake: {
          format: f.name.split('.').pop().toLowerCase(),
          content: reader.result.split(',')[1],
          strict_history: true,
        },
      });
      send.disabled = false;
    };
    reader.readAsDataURL(f);
  };
}
$('intake').onclick = showIntake;
$('make-annual').onclick = () => local('assemble_draft', { ref: '' });
$('tools').onclick = tools;
async function loadStyle() {
  const { report } = await request('preferences');
  $('styleLabel').textContent = styles[report] || '';
  return report;
}
async function preferences() {
  try {
    const style = await loadStyle();
    panel(
      '汇报偏好',
      `<p>在本机当前工作区跨对话使用。只保存你明确选择的写作格式。预算、现场判断和项目选区留在各自的对话里。</p>
 <h3>当前格式 · ${esc(styles[style] || '未设置')}</h3>
 <div class="actions"><button data-style="two_sentences">两句话汇报</button><button data-style="checklist">清单式汇报</button></div>
 <p>也可以直接说“以后都用两句话汇报”或“删除汇报偏好”。</p>${style ? '<button id="forget" class="action">删除汇报偏好</button>' : ''}`,
      false
    );
    async function change(value) {
      try {
        await request('preferences/report', value ? { style: value } : null, value ? 'PUT' : 'DELETE');
        await preferences();
        toast(value ? '已保存到本机，下一轮生效。' : '已删除汇报偏好。');
      } catch (e) {
        toast(e.message);
      }
    }
    $('panel')
      .querySelectorAll('[data-style]')
      .forEach((b) => (b.onclick = () => change(b.dataset.style)));
    if ($('forget')) $('forget').onclick = () => change(null);
  } catch (e) {
    toast(e.message);
  }
}
$('preferences').onclick = preferences;
$('privacy').onclick = () =>
  panel(
    '模型与资料范围',
    `<h2>DeepSeek · 脱敏对话</h2><p>${meta.provider.local_only ? '本次启动已关闭远程调用' : meta.provider.limit == null ? '工作室不设累计次数上限' : `本次试验上限 ${meta.provider.limit} 次`}。日常账本已记录 ${meta.provider.used} 次请求，旧联调与研究评价另计。每轮最多 3 次，已发出的请求即使取消也可能计费。</p>
 <h3>发送前检查预览</h3><p>请先去掉个人信息、单位、地点、原表和条文原文。模型可接收脱敏目标、最近 3 轮摘要、汇报格式与去标识统计。自动替换无法识别全部敏感内容。</p>
 <h3>在本机继续</h3><p>任务、成果和选区保存在本机服务。关闭网页不会取消任务。重开后可按原表行号继续。旧版浏览器记录只读。删除对话不会清除独立偏好、已导出文件、备份、受管档案或调用账本。</p>`,
    false
  );
$('menu').onclick = () => document.body.classList.toggle('fold');
document.querySelector('main').addEventListener(
  'click',
  (e) => {
    if (small() && !document.body.classList.contains('fold') && !e.target.closest('#menu'))
      document.body.classList.add('fold');
  },
  true
);
$('new').onclick = fresh;
$('clear').onclick = async () => {
  if (!thread.task_id || sending) return;
  panel(
    '删除当前对话',
    `<p>将停止本轮并从本机工作区移除“${esc(thread.title)}”的对话、成果、选择和运行记录。</p><p>汇报偏好、受管档案、计费记录、导出和备份会保留。此操作仅作逻辑删除。</p><div class="actions"><button id="keep">保留对话</button><button id="remove">确认删除</button></div>`,
    false
  );
  const current = thread;
  $('keep').onclick = () => ($('drawer').hidden = true);
  $('remove').onclick = async () => {
    try {
      await request('threads/' + current.thread_id, null, 'DELETE');
      if (current === thread) fresh();
      await refreshList();
      toast('已删除当前对话。');
    } catch (e) {
      toast(e.message);
    }
  };
};
$('history').onclick = (e) => {
  const b = e.target.closest('[data-thread]');
  if (!b || sending) return;
  if ('old' in b.dataset) reset(legacy[b.dataset.thread]);
  else reopen(threads[b.dataset.thread].task_id);
};
$('files').onclick = files;
$('back').onclick = files;
$('close').onclick = () => {
  $('drawer').hidden = true;
  tableOpening++;
};
$('export').onclick = () => exportChat(thread.turns);
$('route').onchange = () => {
  thread.ctx = { plan: meta.plan, route: $('route').value, ref: '' };
  activeView = null;
  scope();
  save();
  updateDraft();
  $('drawer').hidden = true;
};
$('review').onclick = () => {
  previewOpen = !previewOpen;
  updateDraft();
};
$('ideas')
  .querySelectorAll('button')
  .forEach((b) => (b.onclick = () => setDraft(b.textContent.trim())));
function amend() {
  if (!prepared || sending) return;
  return submit({ text: $('question').value.trim(), preview: prepared }, 'amend');
}
$('amend').onclick = amend;
$('question').oninput = updateDraft;
$('send').onclick = () => (running() || thread.pending ? submit({}, 'cancel') : send());
$('question').onkeydown = (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    send();
  }
};
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') $('drawer').hidden = true;
});
function oldRecords() {
  const list = [];
  try {
    for (const key of Object.keys(localStorage).filter((k) => /^road-workspace-[a-f0-9]{24}$/.test(k))) {
      const plan = key.slice('road-workspace-'.length);
      try {
        for (const t of JSON.parse(localStorage.getItem(key) || '[]')) {
          if (!Array.isArray(t.turns) || !t.ctx || t.ctx.plan !== plan) continue;
          list.push({ ...t, legacy: true, read_only: true, binding: plan === meta.plan ? meta : { plan } });
        }
      } catch {}
    }
  } catch {}
  return list;
}
async function init() {
  meta = await (await fetch('/api/workspace', { cache: 'no-store' })).json();
  $('baseline').textContent =
    `已连接 ${meta.routes.length} 个路段 · 检测资料截至 ${meta.cutoff.replaceAll('-', '.')}`;
  legacy = oldRecords();
  reset();
  if (!meta.session_version) {
    thread.read_only = true;
    status(meta.provider);
    notice('当前仍连接到旧服务，请重启养护工作室后使用连续对话。');
    return;
  }
  await Promise.all([refreshList(), loadStyle()]);
  const saved = cursor();
  const recent = threads.find((t) => t.task_id === saved.task) || threads[0];
  if (recent) await reopen(recent.task_id, recent.task_id === saved.task ? saved : {});
}
init().catch(() => toast('工作区加载失败，请确认本地服务已启动。'));
