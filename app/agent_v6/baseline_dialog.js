// Compare existing local results without writing a chat turn or starting a planner.
import { dialogContent, request } from "./project_dialogs.js";
import { renderBaselineCheck } from "./artifact_views.js";

function node(tag, text, cls) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (cls) item.className = cls;
  return item;
}

export function baselineQuestion(text) {
  const identifiers = [...new Set(text.match(/\bart_[\da-f]{16}\b/g) || [])];
  if (!/K\s*\d+\s*\+\s*\d+/i.test(text)) return null;
  if (identifiers.length === 2) return identifiers;
  // An existing plan baseline and a forecast at the same station can be
  // reconciled locally only after the engineer chooses the two versions.
  return text.includes("预测") && text.includes("基线") && (text.includes("项目库") || text.includes("方案"))
    && text.includes("核") ? [] : null;
}

export async function openBaselineCheck(dialog, project, query = "") {
  const path = "projects/" + encodeURIComponent(project) + "/baseline_checks";
  const root = dialogContent(dialog, "预测与方案同桩核对",
    "选择同项目、同数据和参数版本、同一起报年的两份成果。只读核对，不调用模型或重排。");
  const notice = node("p", "读取当前项目的已提交成果…", "muted");
  root.append(notice);
  let sources;
  try {
    sources = (await request(path)).sources;
  } catch (error) {
    notice.textContent = error.message;
    return;
  }
  if (!notice.isConnected || !dialog.open) return;
  const selection = baselineQuestion(query);
  const pair = selection?.length === 2 ? selection : null;
  const form = node("form", null, "dialog-form baseline-form");
  const output = node("section", null, "baseline-results");
  output.setAttribute("aria-live", "polite");
  const field = (label, control) => {
    const wrap = node("label", null, "field");
    control.setAttribute("aria-label", label);
    wrap.append(node("span", label), control);
    form.append(wrap);
    return control;
  };
  function choose(kind, name) {
    const select = node("select");
    select.required = true;
    const list = sources.filter(r => r.kind === kind);
    select.append(new Option(list.length ? "请选一份成果" : "本项目暂无可核对的成果", ""));
    for (const r of list) {
      const item = [r.title, `第 ${r.turn} 轮`, r.year ? `基年 ${r.year}` : "", r.route,
        r.metric, r.horizon ? `${r.horizon} 年期` : "", r.sections != null ? `${r.sections} 段` : "",
        r.artifact_id].filter(Boolean).join(" · ");
      select.append(new Option(item, r.artifact_id));
    }
    const value = pair ? list.find(r => pair.includes(r.artifact_id)) : list.length === 1 ? list[0] : null;
    select.value = value?.artifact_id || "";
    return field(name, select);
  }
  const forecast = choose("forecast","无养护预测成果");
  const plan = choose("plan","养护方案成果");
  const location = field("核对位置（留空核对全部预测单元）",node("input"));
  location.maxLength = 500;
  location.placeholder = "路线编号、方向、车道及起讫桩号";
  location.value = query;
  const submit = node("button", "只读核对", "action-button");
  submit.type = "submit";
  form.append(submit);
  notice.textContent = pair && (!forecast.value || !plan.value) ?
    "未找到这两份已提交的预测与规划成果。请检查原项目和成果编号，未重排。" :
    selection ? "请选择要核对的原预测和方案。本次只读，不会生成新方案。" : "";
  notice.setAttribute("role","status");
  root.append(form, output);
  const check = async () => {
    if (submit.disabled || !form.reportValidity()) return;
    const controls = [submit, forecast, plan, location];
    controls.forEach(el => el.disabled = true);
    notice.textContent = "正在核对原始成果、方向、车道和桩号…";
    output.replaceChildren();
    try {
      const result = await request(path, {artifact_ids:[forecast.value,plan.value],location:location.value.trim()});
      if (!output.isConnected || !dialog.open) return;
      renderBaselineCheck(output, result);
      notice.textContent = "";
    } catch (error) {
      notice.textContent = error.message;
    } finally {
      controls.forEach(el => el.disabled = false);
    }
  };
  form.addEventListener("submit", e => { e.preventDefault(); check(); });
  form.addEventListener("input", () => { output.replaceChildren(); notice.textContent = ""; });
  if (pair && forecast.value && plan.value) await check();
}
