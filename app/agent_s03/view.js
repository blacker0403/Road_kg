// Original labels and values always become text nodes, including spreadsheet formulas.
export const $ = id => document.getElementById(id);
export function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key.startsWith("aria-")) node.setAttribute(key, value);
    else node[key] = value;
  }
  node.append(...children.flat(Infinity).filter(v => v !== false && v != null));
  return node;
}
export const box = (className, ...children) => el("div", {className}, ...children);
export const row = (...children) => box("row", ...children);
export const title = text => el("h2", {}, text);
export const sub = text => el("h3", {}, text);
export const muted = text => el("small", {}, text);
export const bold = text => el("strong", {}, text);
export const button = (text, onclick, className = "", attrs = {}) =>
  el("button", {type:"button", className, onclick, ...attrs}, text);
export const field = (name, attrs = {}) => el("input", {"aria-label":name, ...attrs});
export const label = (name, control) => el("label", {}, name, control);
export const fold = (name, ...children) => el("details", {}, el("summary", {}, name), ...children);
export const format = time => new Date(time).toLocaleString("zh-CN", {hour12:false});
// A physical Excel cell with no content is null. Suppressed cells are never sent here.
export const show = value => value === undefined ? "未提供" : value === null || value === "" ? "空白" : String(value);
export const station = m => "K" + Math.floor(m / 1000) + "+" + String(Math.floor(m % 1000)).padStart(3, "0")
  + (m % 1 ? String(Number((m % 1).toFixed(6))).slice(1) : "");
export const extent = (a,b) => station(a) + " – " + station(b);

export function picker(name, options, selected, onchange, disabled = false) {
  return el("select", {"aria-label":name, onchange, disabled},
    Object.entries(options).map(([value, text]) => el("option", {value, selected:value === selected}, text)));
}
export function table(name, headers, rows) {
  return el("div", {className:"table", tabIndex:0, role:"region", "aria-label":name},
    el("table", {}, el("thead", {}, el("tr", {}, headers.map(h => el("th", {scope:"col"}, h)))),
      el("tbody", {}, rows.map(cells => el("tr", {}, cells.map(cell => el("td", {}, cell)))))));
}
export function pages(data, total, go) {
  const last = Math.ceil(total / data.size);
  if (last <= 1) return null;
  return row(button("上一页", () => go(data.page - 1), "", {disabled:data.page === 1}),
    muted("第 " + data.page + " / " + last + " 页"),
    button("下一页", () => go(data.page + 1), "", {disabled:data.page >= last}));
}
export function timeline(events, files = [], sheets = []) {
  const labels = {completed:"完成", running:"开始", fallback:"已回退", cancelled:"已取消"};
  return box("timeline", title("工作步骤"), !events.length && muted("操作后在这里查看本轮记录。"),
    [...events].reverse().map(event => {
      const sheet = sheets.find(s => s.id === event.object_id);
    const target = files.find(f => f.file_id === event.object_id)?.name
        || sheet?.sheet_name || sheet?.name;
      return box("event", bold(event.stage), target && muted(target),
        muted([event.actor, labels[event.status] || event.status,
          new Date(event.time).toLocaleTimeString("zh-CN", {hour12:false})].join("　")));
    }));
}
