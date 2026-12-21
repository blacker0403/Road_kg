import {el, box, button, field, label, picker, title, sub, bold, row, muted, fold, table, extent, show} from "./view.js";

const roles = {survey:"检测明细", candidate:"待核明细", cover:"说明页", summary:"汇总",
  traffic:"交通量", structure:"结构", damage:"病害", maintenance:"养护", price:"价格",
  prediction:"其他评分", hidden:"隐藏表", unknown:"用途待核"};
const analysisStatus = {local:"本机识别", protected:"保留原决定", failed:"模型未返回，改用本机识别",
  limit:"已达本轮请求上限，请手动核对", qwen:"内网模型建议"};
const years = s => s.year || s.years?.join("、") || "检测期待核";
export const sheetName = s => s.sheet_name || s.name;
const role = s => s.role === "candidate" && Object.values(s.mapping).includes("pci_standard_t") ? "检测明细" : roles[s.role];
const rowCount = s => (s.rows > 0 || s.selectable) && s.rows != null && s.rows + " 行";
const status = s => s.selected ? "已采用" : s.selectable ? "未采用" : "仅盘点";

export function inventory(draft, current, open) {
  return draft.files.map(f => box("file", sub(f.name),
    draft.sheets.filter(s => s.file_id === f.file_id).map(s =>
      button([row(bold(sheetName(s)), el("span", {className:s.selected ? "ok" : ""}, status(s))),
        muted([role(s), rowCount(s), s.selectable && years(s), s.locked && "已锁定"].filter(Boolean).join("　"))],
      () => open(s), "nav-item", {"aria-current":s.id === current ? "true" : "false"}))));
}

function controls(sheet, edit) {
  const locked = sheet.locked;
  const headers = Object.values(sheet.units);
  const fixed = new Set(headers.filter(Boolean));
  const complete = headers.length === 2 && headers.every(Boolean);
  const options = {"":sheet.unit_hint || (complete ? "按原表" : "待指定")};
  for (const [key,name] of Object.entries({m:"米", km:"千米"})) {
    if (!fixed.size || fixed.has(key)) options[key] = name;
  }
  const unit = picker("桩号单位", options, sheet.stake_unit || "",
    e => edit(sheet, {stake_unit:e.target.value || null}), locked || complete);
  const hasYear = Object.values(sheet.mapping).some(v => ["as_of_year","survey_date"].includes(v));
  const year = field("整表检测年", {type:"number", min:1900, max:2099, value:sheet.year ?? "", placeholder:"年份",
    disabled:locked, onchange:e => edit(sheet, {year:e.target.value ? Number(e.target.value) : null})});
  return row(el("label", {}, field("采用此表", {type:"checkbox", checked:sheet.selected, disabled:locked,
    onchange:e => edit(sheet, {selected:e.target.checked})}), "采用此表"), label("桩号", unit),
    !hasYear && label("检测年", year), button(locked ? "解除锁定" : "锁定此表", () => edit(sheet, {locked:!locked})));
}

function mapping(sheet, {fields, protected_fields}, analysis, edit) {
  const fixed = new Set(Object.values(sheet.original_mapping).filter(key => protected_fields.includes(key)));
  const available = Object.fromEntries(Object.entries(fields).filter(([key]) => !fixed.has(key)));
  const rows = sheet.columns.map(col => {
    const original = sheet.original_mapping[col], target = sheet.mapping[col];
    const protectedField = fixed.has(original);
    const choices = {"":"不采用", ...(original ? {[original]:fields[original]} : available)};
    const profile = sheet.profiles?.[col], example = profile?.example;
    const suggestion = analysis?.suggestions[col];
    const apply = next => edit(sheet, {mapping:{[col]:next}});
    const source = example ? [bold(show(example.raw_value)), muted(example.cell)] : muted("未展示");
    const unit = sheet.units[col] || (["start_m","end_m"].includes(target) && (sheet.unit_hint || sheet.stake_unit));
    return [box("column", bold(col), muted((profile?.nonempty ?? "—") + " 行非空")),
      box("sample", source), box("target", picker(col + "的目标字段", choices, target || "", e => apply(e.target.value),
        sheet.locked || protectedField || (!original && !sheet.candidates[col])),
      suggestion && !fixed.has(suggestion) && !target && button("采用建议 · " + fields[suggestion], () => apply(suggestion), "link", {disabled:sheet.locked})),
      box("basis", sheet.reasons[col], unit && muted("单位 " + unit))];
  });
  return table("字段映射与原格示例", ["原列 / 影响行数","原值示例","目标字段","依据与单位"], rows);
}

function decisions(sheet, edit) {
  const number = field("排除原表行号", {type:"number", min:sheet.header_rows + 1, max:sheet.last_row,
    placeholder:"行号", required:true, disabled:sheet.locked});
  const remove = (key, value) => {
    const next = {...sheet[key]};
    delete next[value];
    edit(sheet, {[key]:next});
  };
  return box("decisions", sub("原表行决定"),
    el("form", {className:"row", onsubmit:e => {
      e.preventDefault();
      edit(sheet, {exclude_rows:[...new Set([...sheet.exclude_rows, Number(number.value)])]});
    }}, label("排除原表行号", number), el("button", {disabled:sheet.locked}, "排除此行")),
    sheet.exclude_rows.map(n => row("第 " + n + " 行已排除", button("撤回排除", () =>
      edit(sheet, {exclude_rows:sheet.exclude_rows.filter(i => i !== n)}), "link", {disabled:sheet.locked}))),
    Object.entries(sheet.materials).map(([n, reason]) => row("第 " + n + " 行确认沥青", bold(reason),
      button("撤回依据", () => remove("materials", n), "link", {disabled:sheet.locked}))),
    Object.entries(sheet.resolutions).map(([id, source]) => row("采信原格 " + source.slice(0, 10),
      button("撤回采信", () => remove("resolutions", id), "link", {disabled:sheet.locked}))));
}

export function reviewSheet(draft, sheet, catalog, edit) {
  const checked = Object.entries(sheet.manual_mapping).some(([col,key]) => key && sheet.mapping[col] === key);
  const analysis = draft.analysis?.sheets.find(s => s.sheet_id === sheet.id);
  const same = draft.sheets.filter(s => s.id !== sheet.id && s.signature === sheet.signature
    && !s.locked && !s.manual && s.selectable);
  const share = () => edit(sheet, {mapping:{...sheet.manual_mapping, ...sheet.mapping},
    ...(sheet.stake_unit ? {stake_unit:sheet.stake_unit} : {})}, true);
  return box("review", row(title(sheetName(sheet)), muted(role(sheet)), muted(status(sheet)), checked && el("span", {className:"ok"}, "已人工核对映射")),
    muted([sheet.sheet_name && sheet.name, sheet.selectable && years(sheet), rowCount(sheet),
      sheet.range_m?.length === 2 && extent(...sheet.range_m)].filter(Boolean).join("　")),
    sheet.selectable && controls(sheet, edit),
    sheet.issues.length > 0 && (checked || sheet.manual_unit ? fold("盘点时的提示", sheet.issues.map(text => el("p", {}, text)))
      : box("hint", sheet.issues.map(text => el("p", {}, text)))),
    analysis && box("advice", bold(analysisStatus[analysis.status]), analysis.role && "　" + analysis.role,
      analysis.review && "　" + analysis.review, draft.analysis.fallback && "　可手动核对"),
    sheet.selectable && mapping(sheet, catalog, analysis, edit),
    !!same.length && sheet.selectable && !sheet.locked && row(button("批用到同结构表（" + same.length + "）", share),
      muted("只同步映射与单位，跳过手改和锁定表。")),
    sheet.selectable && decisions(sheet, edit));
}

export function issues(view, draft, edit, open) {
  const find = id => draft?.sheets.find(s => s.id === id);
  return box("issues", title("核查事项（" + view.issue_count + "）"),
    !view.issue_count && muted("本次未报告问题。"),
    view.issues.map(issue => {
      const sheet = find(issue.sheet_id);
      const canEdit = sheet && !sheet.locked;
      const reason = field("第 " + issue.row + " 行沥青依据", {placeholder:"填写材质依据", maxLength:512, required:true});
      return box("issue", bold(issue.message),
        issue.sources.map(src => {
          const s = find(src.sheet_id);
          const ref = [src.file, src.sheet, src.cell || "第 " + src.row + " 行"].join("　");
          return box("issue-source", s ? button(ref, () => open(s), "link") : muted(ref),
            row(src.raw_value != null && bold(show(src.raw_value)),
              canEdit && issue.code === "conflict" && issue.fact_id && issue.sources.length > 1 && src.state === "observed" &&
              button("采信 " + src.value, () => edit(sheet, {resolutions:{...sheet.resolutions, [issue.fact_id]:src.id}})),
              s && !s.locked && !["non_asphalt","excluded"].includes(issue.code) && src.row &&
              button("排除第 " + src.row + " 行", () => edit(s, {exclude_rows:[...new Set([...s.exclude_rows, src.row])]}), "link")));
        }),
        sheet && !issue.sources.length && button(sheetName(sheet) + "　原行 " + issue.row, () => open(sheet), "link"),
        sheet?.locked && muted("先在工作表解除锁定再修改。"),
        canEdit && issue.code === "unknown" && el("form", {onsubmit:e => {
          e.preventDefault();
          edit(sheet, {materials:{...sheet.materials, [issue.row]:reason.value.trim()}});
        }}, reason, el("button", {}, "确认沥青")));
    }));
}

export function summary(view) {
  const s = view.summary, c = view.changes;
  const counts = [["新增实测",s.observed_added],["仅留来源",s.source_only],["重复",s.duplicates],
    ["待核",s.pending_rows],["排除",s.excluded],["冲突",s.conflicts]];
  return box("report",
    box("counts", counts.map(([label,n]) => el("span", {}, label + " " + n))),
    c && el("p", {}, "记录新增 " + c.added + "，更新 " + c.updated + "，移除 " + c.removed +
      "。来源新增 " + c.sources_added + "，移除 " + c.sources_removed + "。"),
    !!c?.retained && box("hint", c.retained + " 处异值暂沿用已采信值。"),
    !!s.pending_rows && box("hint", "仅计入可用实测。" + (s.unknown ? "材质待核 " + s.unknown + " 行不纳入。" : "") +
      (s.conflicts ? "未决异值不作为新实测。" : "")),
    row(bold("有效覆盖 " + (s.effective_m / 1000) + " km"),
      muted("可比年份　" + (s.comparable_years.map(group => group.join("、")).join(" / ") || "暂无"))),
    muted(s.coverage_basis),
    s.coverage?.map(y => fold(y.year + " 年　" + y.effective_m / 1000 + " km",
      y.ranges.map(r => el("p", {}, [r.scope.section, r.scope.route, extent(r.start_m,r.end_m),
        r.scope.grains.map(g => g.filter(Boolean).join(" / ") || "汇总").join("、")].filter(Boolean).join("　"))))),
    s.corrections?.length > 0 && fold("补正建议", s.corrections.map(t => el("p", {}, t))));
}
