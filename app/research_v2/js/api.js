export const $ = id => document.getElementById(id);
export const esc = value => String(value ?? '—').replace(/[&<>"']/g,
  ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
export const number = (value, digits = 0) => value == null ? '—' :
  Number(value).toLocaleString('zh-CN', { maximumFractionDigits: digits, minimumFractionDigits: digits });
export const pct = (value, digits = 1) => value == null ? '—' : number(value * 100, digits) + '%';
export const yuan = value => value == null ? '—' : value >= 10000 && value % 100 === 0
  ? (value / 10000).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + ' 万元'
  : number(value, Number.isInteger(value) ? 0 : 2) + ' 元';
export const directionName = code => ({ UP: '上行', DOWN: '下行' })[code] ?? code;
export const gapName = key => ({ pure_candidates: '仅候选单元', allow_gap_bridging: '允许过渡连接' })[key] ?? key;
export const gradeName = key => ({ expressway: '高速公路', class_1: '一级公路', class_2: '二级公路',
  class_3: '三级公路', class_4: '四级公路' })[key] ?? key;
export function stake(metres) {
  const m = Math.round(metres * 1e6) / 1e6;
  const [whole, decimal] = String(Math.round((m % 1000) * 1e6) / 1e6).split('.');
  return 'K' + Math.floor(m / 1000) + '+' + whole.padStart(3, '0') + (decimal ? '.' + decimal : '');
}

export function options(id, values, selected, label = x => x) {
  $(id).replaceChildren(...values.map(x => new Option(label(x), x, false, x === selected)));
}
export function error(error) {
  if (error.name !== 'AbortError') $('notice').textContent = '读取失败 · ' + error.message;
}

// A newer selection supersedes an outstanding request for the same panel.
const requests = new Map();
export async function api(path, params = {}, body = null, key = path) {
  requests.get(key)?.abort();
  const controller = new AbortController();
  requests.set(key, controller);
  const url = new URL('/api/v3_research/' + path, location.href);
  for (const [k, v] of Object.entries(params)) if (v != null && v !== '') url.searchParams.set(k, v);
  const init = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
  const response = await fetch(url, { ...init, signal: controller.signal });
  const result = await response.json();
  controller.signal.throwIfAborted();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '参数无效');
  return result;
}
