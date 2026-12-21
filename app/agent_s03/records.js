import {$, el, box, button, field, label, title, bold, row, muted, fold, table, extent, show, format} from "./view.js";

const states = {observed:"实测", blank:"空白", not_tested:"未检测", not_provided:"未提供", invalid:"无效",
  formula:"公式", conflict:"冲突"};
const filters = {year:"检测年", route:"路线", section:"管理段", direction:"方向", lane:"车道"};
const describe = scope => Object.entries(filters).filter(([key]) => scope[key] != null)
  .map(([key, label]) => label + " " + scope[key]).join("　");

export function queryForm(query, current = {}, runId) {
  const restriction = current.fact_id && row(bold("仅查选定记录"), field("选定记录", {
    type:"hidden", name:"fact_id", value:current.fact_id
  }), button("取消单条限定", () => restriction.remove(), "link"));
  const inputs = Object.entries(filters).map(([key,name]) => label(name,
    field(name, {name:key, value:current[key] ?? "", placeholder:key === "year" ? "最新" : "全部",
      ...(key === "year" ? {type:"number", min:1900, max:2099} : {maxLength:250})})));
  return el("form", {className:"query", onsubmit:e => {
    e.preventDefault();
    const data = Object.fromEntries([...new FormData(e.target)].map(([key,v]) => [key,v.trim()]).filter(([,v]) => v));
    if (data.year) data.year = Number(data.year);
    if (runId) data.run_id = runId;
    query(data);
  }}, restriction, box("filters", inputs), row(field("输入问题", {name:"question", maxLength:1000,
    placeholder:"查 PCI，或追问原表在哪、上次做过哪些操作"}), el("button", {className:"primary"}, "查询实测")));
}

export function result(q) {
  return box("answer", muted(describe(q.scope)),
    row(title("标准 PCI 等权平均"), q.mean != null ? bold(q.mean.toFixed(2) + " 分")
      : q.means.length ? "按评分版本分列" : "无有效实测"),
    q.means.length > 1 && q.means.map(m => row(m.score_version ?? "版本未注明", m.count + " 条", bold(m.mean.toFixed(2) + " 分"))),
    el("p", {}, "计入 " + q.count + " / " + q.total + " 条，另剔除重叠汇总 " + q.summary_excluded + " 条。"),
    muted(Object.entries(q.state_counts).map(([key,n]) => states[key] + " " + n).join("　")),
    q.original_execution && muted("回看 " + format(q.time) + " 的原成果，已重新核对出处。"));
}

export function facts(rows, fields, source, inspect) {
  if (!rows.length) return muted("本页没有记录。");
  return table("原始测值与全部出处", ["路段与检测期","方向 / 车道","实测与状态","原格与来源"],
    rows.map(f => {
      const primary = f.sources.find(s => s.id === f.primary_source_id);
      const value = f.state === "observed" ? f.pci ?? primary?.value : null;
      return [box("location", bold([f.section, f.route, f.year].filter(Boolean).join("　")), muted(extent(f.start_m, f.end_m)),
        muted([f.survey_date, f.batch, f.score_version].filter(Boolean).join("　"))),
      [f.direction || "方向未分", muted(f.lane ? f.lane + " 车道" : "无车道细分")],
      [bold(value == null ? states[f.state] : value + " " + (primary?.unit || "")), muted(fields[f.indicator] || f.indicator),
        f.pending_conflict && muted("异值待核，沿用基版"),
        inspect && f.indicator === "pci_standard_t" && button("单独查询", () => inspect({fact_id:f.id}), "link")],
      f.sources.map(s => {
        const name = [s.file, s.sheet, s.cell, show(s.raw_value), s === primary && f.state === "observed" && "已采信"]
          .filter(Boolean).join("　");
        return source ? button(name, () => source(s.id), "link origin") : box("origin", name);
      })];
    }));
}

export function original(data, fields) {
  const s = data.source, dialog = $("source");
  dialog.replaceChildren(box("between", title("原表第 " + s.row + " 行"), button("关闭原行", () => dialog.close())),
    muted(s.file + "　" + s.sheet + "　" + s.cell + "　版本 " + data.version),
    box("answer", row(bold(s.header + "　" + show(s.raw_value)), fields[s.field] || s.field, s.unit || ""),
      muted("已核验原件摘要与原格　" + s.transform), s.material_evidence && muted("材质依据　" + s.material_evidence)),
    table("原行逐列读数", ["原列","原值"], Object.entries(data.row).map(([col,v]) =>
      [col, col === s.header ? bold(show(v)) : show(v)])),
    fold("核验标识", muted("文件 SHA-256　" + s.sha256), muted("项目　" + data.project_id),
      muted("事实　" + data.fact_id), muted("原格　" + s.id)));
  dialog.onclose = () => {if (!dialog.open) dialog.replaceChildren();};
  dialog.showModal();
}

export function runs(history, replay) {
  return box("runs", title("查询历史"), !history.total && muted("此版还没有查询。"),
    history.runs.map(q => button([bold("回看　" + describe(q.scope)), muted(format(q.time) + "　" + q.count + " 条实测")],
      () => replay(q.run_id), "nav-item")));
}
