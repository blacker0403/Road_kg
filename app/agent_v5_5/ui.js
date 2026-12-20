"use strict";

const $ = id => document.getElementById(id);
const apiRoot = "/api/v5_5";
const dialog = $("importDialog");
const input = $("message");
const statusNames = new Map([
  ["delivered", "已交付"], ["partial", "部分完成"], ["needs_clarification", "待确认"],
  ["blocked_missing_data", "待补资料"], ["failed", "未完成"]
]);
let project, sessionId, busy = false, offline = false;
let projects = [], sessions = [];
let uploadLimits;

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value != null) node.textContent = String(value);
  if (className) node.className = className;
  return node;
}

async function api(path, body) {
  const options = {cache:"no-store", redirect:"error", signal:AbortSignal.timeout(180000)};
  if (body) {
    options.method = "POST";
    if (body instanceof FormData) options.body = body;
    else {
      options.headers = {"Content-Type":"application/json"};
      options.body = JSON.stringify(body);
    }
  }
  let response;
  try {
    response = await fetch(apiRoot + path, options);
  } catch (error) {
    throw new Error(error.name === "TimeoutError" ? "等待超时，请刷新历史核对是否已完成。" : "无法连接本地服务，请检查连接后刷新。");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    throw new Error(typeof data?.detail === "string" ? data.detail : "服务响应异常（" + response.status + "），请刷新后重试。");
  }
  return data;
}

function notice(text, error = false) {
  $("status").className = error ? "error" : "";
  $("status").textContent = text;
}

function lock(value) {
  busy = value;
  for (const id of ["project", "new", "upload", "attach", "send"]) $(id).disabled = busy || !project;
  for (const id of ["import", "refresh", "confirm", "cancel", "examples"]) $(id).disabled = busy;
  $("confirm").textContent = busy && dialog.open ? "正在导入…" : "导入";
  $("history").inert = $("prompts").inert = $("turns").inert = busy;
  input.readOnly = busy;
  $("send").disabled ||= !input.value.trim();
}

async function run(label, task) {
  if (busy) return;
  lock(true);
  notice(label);
  $("error").textContent = "";
  try {
    const done = await task();
    notice(done || "");
  } catch (error) {
    notice(error.message, true);
    if (dialog.open) {
      $("error").textContent = error.message;
      $("file").focus();
    }
  } finally {
    lock(false);
  }
}

function artifactLink(url, preview) {
  if (typeof url !== "string") return null;
  let target;
  try { target = new URL(url, location.origin); } catch { return null; }
  const format = target.searchParams.get("format");
  if (target.origin !== location.origin || target.username || target.password || !target.searchParams.get("sid") ||
      !/^\/api\/v5_5\/artifacts\/[a-zA-Z0-9_.-]+$/.test(target.pathname) ||
      target.searchParams.getAll("format").length !== 1 ||
      !(preview ? format === "html" : ["csv", "json"].includes(format))) return null;
  const link = element("a", preview ? "查看完整表格 ↗" : "下载 " + format.toUpperCase());
  link.href = target.href;
  link.rel = "noopener noreferrer";
  if (preview) link.target = "_blank";
  else link.download = "";
  return link;
}

const tableLayout = new ResizeObserver(entries => {
  for (const {target} of entries) {
    target.previousElementSibling.querySelector(".scrollHint").hidden = target.scrollWidth <= target.clientWidth;
  }
});

// Only the chat preview changes order. Keep every supplied column and the original files.
function previewColumns(columns) {
  let first;
  if (columns.includes("实测对照") && columns.includes("推演减实测分")) {
    first = ["指标","推演年","推演分","实测分","推演减实测分","实测对照","来源","对照行","基期年","基期分","年降幅分"];
  } else if (columns.includes("复核区段")) {
    first = ["复核区段","区段起点m","区段终点m","区段记录数","复核条件","行号","年份","方向","车道","先核分项","核查顺序"];
  } else if (columns.includes("事项序号") && columns.includes("异常类型")) {
    first = ["核查事项","事项序号","异常类型","核对状态","应核原件","建议复核岗位","核查工作","对应范围","行号","来源"];
  } else if (columns.includes("统一编号")) {
    first = ["统一编号","行号","起点m","终点m","构造物衔接","衔接","冲突列","原记录数","方向","车道","年份","新增覆盖m"];
  } else if (columns.includes("顺序") && columns.includes("窗口余量天")) {
    first = ["顺序","窗口余量天","作业期暴露车次","绕行成本万元","后段等待损失分","后段开工前PCI试算",
      "前段暴露车次","后段暴露车次","后段基期PCI","占用天数","完工PCI"];
  } else if (columns.includes("盈亏平衡比例%")) {
    first = ["核查项","方案","费用万元","工期天","调查后仍中修万元","串行工期天","盈亏平衡比例%","中修寿命年","中修年均万元","来源"];
  } else if (columns.includes("整套核验") && columns.includes("年度")) {
    first = ["方案","年度","整套核验","用户点选","当年核验","余额","金额单位","可用","支出","转入","新增","余额算式","覆盖行数","占用天数"];
  } else if (columns.includes("安排") && columns.includes("最迟交件日序")) {
    first = ["安排","核验","比较重点","用户点选","交件日序","最迟交件日序","余裕天数","陈述交件日序","陈述减复算天数",
      "最迟可开工日序","每日班组数","班组日","覆盖行数","未覆盖行数","指定基准","较基准交件差天","较基准班组日差","较基准覆盖差行"];
  } else if (columns.includes("累计等待分年")) {
    first = ["情景","情景年份","累计等待分年","本年等待分差","年末值","指标","基期值","触阈判定","等待口径"];
  } else if (columns.includes("审批登记状态")) {
    first = ["行号","引用对照","审批登记状态","在途变更状态","交接待办","核查事项","未核字段","建议复核岗位"];
  } else if (columns.includes("陈述路面") && columns.includes("候选")) {
    first = ["候选","证据性质","适用状态","陈述路面","核验路径","桩差米","陈述长度m","陈述PCI","陈述PQI","陈述RQI"];
  } else if (columns.includes("记录覆盖率%") && columns.includes("费用依据")) {
    first = ["方案","核查项","行号","本轮拟补入","覆盖段数","待核段数","记录覆盖率%","覆盖长度m","工时人日","费用万元","工时减全量人日","费用减全量万元","工时依据","费用依据","纳入状态","核对建议"];
  } else if (columns.includes("通行影响分级")) {
    first = ["核查项","行号","组合","通行影响分级","现场核对","条件判断","覆盖依据","未覆盖米","核验","工作"];
  } else if (columns.includes("方向核对")) {
    first = ["行号","方向","方向核对","缺项","年份","路线","车道","起点m","终点m"];
  } else if (columns.some(key => key.endsWith("复算减陈述分"))) {
    first = ["类型","行号",...columns.filter(key => /陈述均值|同精度复算|复算减陈述分/.test(key)),"记录数","方向","起点m","终点m"];
  } else if (columns.includes("基准判断") && columns.includes("证据性质")) {
    first = ["类型","设施","行号","年份","基准判断","关联状态","关联记录数","前期行号","方向","起点m","终点m","关联设施","重叠m","证据性质"];
  } else if (columns.includes("临界年均降幅")) {
    first = ["来源","情景年份","界值指标","界值分","临界年均降幅","同组近界","边界状态","指标","下界","上界","推迟年数"];
  } else if (columns.includes("入选组合")) {
    first = ["区间","方案","入选组合","试算费用万元","恢复后分","有效提升分","起点分","指标","长度公里","同段被支配"];
  } else if (columns.includes("触阈判定")) {
    first = ["情景","指标","情景年份","年末值","触阈规则","判据界值分","触阈判定","区间首次满足年","首次满足分","算式"];
  } else if (columns.includes("基准核验") && columns.includes("匹配状态")) {
    first = ["类型","年份","方向","路面","前期行号","后期行号","起点m","终点m","匹配状态","基准核验","前转后行号","后溯前行号","后期减前期偏移m"];
  } else if (columns.includes("筛选结论")) {
    first = ["行号","筛选结论","范围状态","年份","路线","方向","起点m","终点m","PQI","PCI","RQI"];
  } else if (columns.includes("中间偏离分")) {
    first = ["核查项","指标","行号","中间年","中间实测分","端点线性参照分","中间偏离分","两段反向","端点净变分"];
  } else if (columns.includes("候选介入年")) {
    first = ["候选介入年","核查项","分析年","介入状态","低于门槛年数下界","低于门槛年数上界","年末SFC","严格低于门槛","支出项","道路现值万元","社会现值万元","合计现值万元","比较口径"];
  } else if (columns.includes("指标顺位") && columns.includes("责任岗位")) {
    first = ["行号","年份","指标","路径","指标顺位","组内批次","责任岗位","原始状态","资源安排","预留元","有值项依据","处置条件"];
  } else if (columns.includes("基层核对状态")) {
    first = ["行号","年份","候选","基层原列","基层陈述","基层核对状态","再生筛选","条件判断","基层专项核查","分项条件","待补或复核"];
  } else if (columns.includes("荷载核查") || columns.includes("主因判定") || columns.includes("同口径连续满分期数")) {
    first = ["行号","年份","构造物","病害原列","主因判定","初筛批次","分层核查","PCI","同口径连续满分期数","时机意见","判别依据","材料核查","工艺核查","开放时点核查","荷载核查","环境核查","处治条件"];
  } else if (columns.includes("调查安排") && columns.includes("对照依据")) {
    first = ["前期行号","行号","前期年份","年份","PCI变化分","PQI变化分","横缝原列差","纵缝原列差","坑槽原列差","调查安排","对照依据","范围状态"];
  } else if (columns.includes("并集米") || columns.includes("空档米")) {
    first = ["核查项","行号","年份","方向","车道","起点m","终点m","并集米","重叠米","空档米","指标","原始状态","情景估值","检验数","平均绝对误差分","可信度","性质"];
  } else if (columns.includes("已推演") || columns.includes("条件缺项")) {
    first = ["核查项","来源","情景","年份","指标","已推演","年末值","假定样本覆盖率百分数","未推演指标","受限判断","原始分差","对照状态","条件缺项","分项复核"];
  } else if (columns.includes("调档等待工作日")) {
    first = ["年份","上行行号","下行行号","上行PQI减下行","路径","首轮范围","全案工时上限","调档等待工作日","排查步骤","取舍依据"];
  } else if (columns.includes("承载核验")) {
    first = ["行号","年份","原表构造物","承载核验","构造物核验","交通核验","资金核验","提前条件"];
  } else if (columns.includes("判据指标")) {
    first = ["行号","方向","判据指标","原测值","单位","比较方式","判据界值","原分减界值","单项判定","双向需求","范围核查"];
  } else if (columns.includes("累计损失分年")) {
    first = ["来源","指标","基期年","基期分","推演年","推演分","累计损失分年","累计损失下界分年","累计损失上界分年","依据"];
  } else if (columns.includes("主项")) {
    first = ["行号","年份","指标","原列状态","原列值","原列单位","组内复核位次","原表分值","与前段差分","与后段差分",
      "范围状态","建议断面m","候选作业段","作业段范围米","协同组","协同范围米","交通假设","可少进场次数","结构边界","原表PCI等级","弯沉核对","既有路网对照","暂记处理","补调处理","对照布点"];
  } else if (columns.includes("陈述年份")) {
    first = ["核查项","指标","陈述年份","陈述值","原表年份","原表值","条件差额分","影响","行号","待补项"];
  } else if (columns.includes("新增缺口") || columns.includes("至少待续行数") || columns.includes("候选归口") || columns.includes("目标年分值")) {
    first = ["核查项","方案","安排","情景","来源","保留方案","待加入","新增缺口","资源单位","合选核验","余裕天数",
      "至少待续行数","候选归口","核验","目标年","目标年分值","判定","预防需求","修复需求","修复减预防"];
  } else if (columns.includes("推演年") && columns.includes("初始费用万元")) {
    first = ["方案","推演年","推演分","同年原表分","初始费用万元","首年余额万元","简单年均万元","来源"];
  } else if (columns.includes("先核分项")) {
    first = ["行号","年份","先核分项","最快下降分项","最大年降分","核查顺序","后续候选","现场核对"];
  } else if (columns.includes("候选") && columns.includes("核验路径")) {
    first = ["行号","年份","方向","路面","候选","备选工艺示例","条件判断","寿期核验","核验路径","估计状态","待补或复核","病害原列"];
  } else if (columns.includes("未核字段") && columns.includes("核查事项")) {
    first = ["行号", "核查事项", "核验状态", "未核字段", "用户补充待核", "建议复核岗位", "复核办法", "等级对照", "PQI减PCI"];
  } else if (columns.includes("方案") && columns.includes("费用元")) {
    first = ["方案", "核查项", "年份", "来源", "覆盖米", "费用元", "追加费用元", "年度预算元", "余额元", "较首项差额元"];
  } else if (columns.includes("组合") && columns.includes("核验")) {
    first = ["组合", "核验", "目标位次", "假设目标位次", "引用行号核对", "用户点选", "目标优选", "余量", "资源", "资源单位", "效果", "效果单位", "负担", "负担单位"];
  } else return columns;
  return [...first.filter(key => columns.includes(key)), ...columns.filter(key => !first.includes(key))];
}

function reviewJump(item, box) {
  const target = box.querySelector(".scroll");
  const label = new Map([["工作单与情景试算","情景试算"],["指标与原表核查","原表核查"],["跨年与成因核查","跨年核查"],
    ["跨期变化与情景取舍","跨期对照"],["分项复核顺序","复核顺序"],["跨资料核对底稿","跨资料核对"],["基准与假设对照","假设对照"],
    ["委托事项逐段核验","逐段核验"],["通行与施工安排对照","通行分级与安排"],["工法与分期条件对照","工法与分期对照"],
    ["委托假设核验","假设核验"],["分段判断与复核依据","分段复核"],
    ["预测指标覆盖与检测条件复核","覆盖与条件"],["空间覆盖与插补核查","缺段与插补"],["同址病害与指标跟踪","病害跟踪"],
    ["抗滑介入时点与折现对照","介入时点"],["逐项追档与补测队列","补测队列"],
    ["现场排查与处置约束","排查约束"],["逐段判据与分向需求","分向判据"],["养护等待期轨迹与累计损失","等待损失"],
    ["跨期基准与外部条件复核","基准复核"],["主项逐段复核","主项复核"],["补充陈述与原表对照","口述对照"],["项目取舍与分期核查","项目取舍"]]).get(item.title);
  if (!target || !label) return null;
  const jump = element("button", "查看"+label+" ↓", "worksheetJump");
  jump.onclick = () => {
    target.focus({preventScroll:true});
    box.scrollIntoView({block:"start"});
  };
  return jump;
}

function worksheetJump(item, box) {
  const rows = item.preview || [];
  const scroll = box.querySelector(".scroll");
  const annual = rows.some(row => Object.hasOwn(row, "整套核验") && Object.hasOwn(row, "年度"));
  const handoff = rows.some(row => Object.hasOwn(row, "安排") && Object.hasOwn(row, "最迟交件日序"));
  const [name, status] = annual ? ["方案","整套核验"] : [handoff ? "安排" : "组合","核验"];
  if (!scroll || !rows.some(row => Object.hasOwn(row, name) && Object.hasOwn(row, status))) return null;
  const facts = [];
  for (const [field, label] of [["用户点选", "点选"], ["比较重点", "重点"], ["指定基准", "基准"], ["目标优选", "目标优选"]]) {
    const selected = new Set(rows.filter(row => row[field] === true && row[name] != null)
      .map(row => [row[name], row[status]].filter(v => v != null).join(" · ")));
    if (selected.size) facts.push(label + " " + [...selected].join("、"));
  }
  const jump = element("button", null, "worksheetJump");
  jump.append(element("span", "方案预览 ↓"));
  for (const fact of facts) jump.append(element("span", fact));
  jump.onclick = () => {
    scroll.focus({preventScroll:true});
    box.scrollIntoView({block:"start"});
  };
  return jump;
}

// Chart values come from the same committed receipt as the CSV. A missing score breaks the line.
function comparisonChart(series) {
  if (!Array.isArray(series) || series.length < 2 || series.length > 6) return null;
  const first = series[0]?.first, metric = series[0]?.metric, count = series[0]?.scores?.length;
  if (!Number.isInteger(first) || !Number.isInteger(count) || count < 2 || count > 51 ||
      !series.every(c => c?.first === first && c.metric === metric && Array.isArray(c.scores) &&
        c.scores.length === count && c.scores.every(v => v == null || (Number.isFinite(v) && v >= 0 && v <= 100)))) return null;
  const section = element("section", null, "trajectory");
  const sensitivity = series.every(c => c.kind === "sensitivity");
  const top = element("div", null, "row");
  const year = element("output");
  top.append(element("strong", (sensitivity ? "单位敏感性 · " : "假设轨迹 · ") + metric), year);
  const svg = (name, attrs, label) => {
    const el = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (const [prop, value] of Object.entries(attrs)) el.setAttribute(prop, value);
    if (label != null) el.textContent = label;
    return el;
  };
  const graph = svg("svg", {viewBox:"0 0 420 142", "aria-hidden":"true"});
  const scores = series.flatMap(c => c.scores.filter(Number.isFinite));
  const floor = Math.max(0, Math.floor((Math.min(...scores, 95) - 1) / 10) * 10);
  const X = i => 39 + 362 * i / (count-1), Y = v => 14 + 96 * (100-v) / (100-floor);
  for (const v of [100, (100+floor)/2, floor]) {
    graph.append(svg("line",{x1:39, y1:Y(v), x2:401, y2:Y(v), stroke:"#dbe4df"}),
      svg("text",{x:29, y:Y(v)+4, "text-anchor":"end"},v));
  }
  graph.append(svg("text",{x:39,y:134},first), svg("text",{x:401,y:134,"text-anchor":"end"},first+count-1));
  const cursor = svg("line", {y1:9,y2:114,stroke:"#5b7069","stroke-dasharray":"3 4"});
  graph.append(cursor);
  const slider = element("input");
  slider.type = "range"; slider.min = "0"; slider.max = String(count-1); slider.value = slider.max;
  slider.setAttribute("aria-label","对照年份");
  const palette = ["#125a50","#9b5023","#415ca3","#8f406d","#5b692e","#2f647a"];
  const legend = element("div", null, "comparisonRows");
  const head = element("div");
  if (sensitivity) legend.classList.add("sensitivity");
  const labels = sensitivity ? ["系数口径",metric+" 分"] : ["方案",metric+" 分","初投","首年预算"];
  for (const label of labels) head.append(element("span",label));
  legend.append(head);
  const fmt = value => Number.isFinite(value) ? String(value) : "待核";
  const tracks = series.map((c,j) => {
    const colour = palette[j];
    const path = c.scores.map((v,i) => v == null ? "" : (i && c.scores[i-1] != null ? "L":"M")+X(i)+" "+Y(v)).join(" ");
    graph.append(svg("path",{d:path,fill:"none",stroke:colour,"stroke-width":2.5,
      "stroke-dasharray":["none","7 3","2 3","11 4 2 4","5 5","12 4"][j]}));
    const dot = svg("circle",{r:4,fill:colour,stroke:"white","stroke-width":1.5});
    graph.append(dot);
    const line = element("div");
    const label = element("span",c.label);
    label.prepend(svg("svg",{viewBox:"0 0 16 10","aria-hidden":"true"}));
    label.firstChild.append(svg("line",{x1:0,y1:5,x2:16,y2:5,stroke:colour,"stroke-width":3}));
    const reading = element("strong",null,"reading");
    const remaining = !Number.isFinite(c.balance) ? "待核" : (c.balance < 0 ? "超 " : "余 ") + fmt(Math.abs(c.balance));
    line.append(label, reading);
    if (!sensitivity) line.append(element("span",fmt(c.cost)),element("span",remaining,c.balance < 0 ? "overBudget":""));
    legend.append(line);
    return i => {
      const value = c.scores[i];
      reading.textContent = fmt(value);
      dot.setAttribute("visibility", value == null ? "hidden" : "visible");
      if (value != null) { dot.setAttribute("cx",X(i)); dot.setAttribute("cy",Y(value)); }
    };
  });
  slider.oninput = () => {
    const i = Number(slider.value);
    year.textContent = (first+i)+" 年";
    slider.setAttribute("aria-valuetext", year.textContent);
    cursor.setAttribute("x1",X(i)); cursor.setAttribute("x2",X(i));
    tracks.forEach(update => update(i));
  };
  slider.oninput();
  const caption = sensitivity ? "拖动年份比较两种代入方式。系数单位未确认，曲线仅供核对，越界后留空。" :
    "金额单位为万元。拖动年份查看推演分，初投和首年预算不随年份改变。";
  section.append(top, graph, slider, legend, element("p",caption,"muted"));
  return section;
}

function artifact(item) {
  const box = element("figure");
  const rows = item.preview || [];
  const fields = previewColumns(item.columns?.length ? item.columns : Object.keys(rows[0] || {}));
  box.append(element("figcaption", (item.title || "核算结果") + " · 共 " + (item.row_count ?? "未知") + " 行 · 预览 " + rows.length + " 行"));
  if (fields.length) {
    const scroll = element("div", null, "scroll");
    const hint = element("span", "左右滚动查看其余列", "scrollHint");
    hint.hidden = true;
    box.firstElementChild.append(hint);
    scroll.setAttribute("aria-label", item.title || "核算结果");
    scroll.setAttribute("role", "region");
    scroll.tabIndex = 0;
    const table = element("table");
    const head = table.createTHead().insertRow();
    for (const field of fields) head.append(element("th", field));
    const body = table.createTBody();
    for (const record of rows) {
      const row = body.insertRow();
      for (const field of fields) {
        const value = Object.hasOwn(record, field) ? record[field] : null;
        const cell = row.insertCell();
        cell.textContent = value == null ? "—" : typeof value === "boolean" ? (value ? "是" : "否") : String(value);
        if (["未核字段","复核办法","用户补充待核","条件判断","核验路径","寿期核验","基准核验","现场核对","待补或复核","复测范围","对照布点","执行条件","暂记处理","补调处理","次年动作","取舍依据","待补项","核验条件","排查步骤","提前条件","偏差风险","应核原件"].includes(field)) cell.classList.add("auditText");
        if (field === "核验状态" || field === "核验" || (value === true && ["用户点选", "目标优选", "比较重点"].includes(field))) cell.className = "emphasis";
      }
    }
    scroll.append(table);
    box.append(scroll);
    tableLayout.observe(scroll);
  }
  const preview = artifactLink(item.preview_url, true);
  const download = artifactLink(item.download_url, false);
  if (preview) box.append(preview);
  if (download) box.append(download);
  return box;
}

function usePrompt(message) {
  input.value = message;
  input.dispatchEvent(new Event("input"));
  input.focus();
}

function question(message) {
  $("welcome").hidden = true;
  const turn = element("article");
  turn.append(element("div", message, "question"));
  $("turns").append(turn);
  return turn;
}

function appendProse(answer, text) {
  // Keep every character, including original whitespace. Break only at sentence boundaries.
  let chunk = "";
  for (const sentence of text.split(/(?<=[。！？])/u)) {
    if (chunk.length >= 76 && !sentence.startsWith("\n") && sentence) {
      answer.append(element("span", chunk));
      chunk = "";
    }
    chunk += sentence;
  }
  if (chunk) answer.append(element("span", chunk));
}

function answerText(text, warnings) {
  const answer = element("div", null, "answer");
  const content = String(text ?? "");
  // Highlight verbatim notices in place. Never paraphrase, trim or remove answer text.
  const ranges = [...warnings].map(w => [content.indexOf(w), w.length])
    .filter(([at]) => at >= 0).sort(([a],[b]) => a-b);
  let cursor = 0;
  for (const [start,length] of ranges) {
    const end = start+length;
    if (end <= cursor) continue;
    if (start > cursor) appendProse(answer, content.slice(cursor,start));
    answer.append(element("span", content.slice(Math.max(start,cursor),end), "warning"));
    cursor = end;
  }
  appendProse(answer, content.slice(cursor));
  return answer;
}

function showResult(turn, result, message) {
  const ok = result.delivery_status === "delivered";
  const warnings = new Set((result.warnings || []).filter(w => typeof w === "string" && w.trim()));
  const answer = answerText(result.answer, warnings);
  turn.append(element("span", statusNames.get(result.delivery_status) || "状态未知", ok ? "badge" : "badge pending"),
    element("span", result.model_used ? "模型参与" : "本地处理", "meta"),
    answer);
  for (const warning of warnings) {
    if (!answer.textContent.includes(warning)) turn.append(element("p", warning, "warning"));
  }
  for (const item of result.artifacts || []) {
    const chart = comparisonChart(item.trajectory);
    if (chart) answer.before(chart);
    const box = artifact(item);
    const jump = worksheetJump(item, box) || reviewJump(item, box);
    if (jump) answer.before(jump);
    turn.append(box);
  }
  const evidence = result.evidence || [];
  const steps = result.steps || [];
  if (evidence.length || steps.length) {
    const details = element("details");
    details.append(element("summary", "依据 " + evidence.length + " 项 · 执行回执 " + steps.length + " 条"));
    for (const item of evidence) {
      details.append(element("strong", [item.id, item.title].filter(Boolean).join(" · ")), element("p", item.summary));
    }
    if (steps.length) {
      const list = element("ol");
      for (const step of steps) list.append(element("li", step));
      details.append(list);
    }
    turn.append(details);
  }
  if (!ok) {
    const edit = element("button", "补充或修改原问题", "link");
    edit.onclick = () => usePrompt(message);
    turn.append(edit);
  }
}

function drawer(open) {
  $("sidebar").classList.toggle("open", open);
  $("menu").setAttribute("aria-expanded", String(open));
  $("shade").hidden = !open;
  document.querySelector("main").inert = open;
  if (open) $("close").focus();
  else if (matchMedia("(max-width:800px)").matches) $("menu").focus();
}

function localTimestamp(value) {
  // Legacy sessions stored UTC without a zone. Explicit offsets always take precedence.
  const match = typeof value === "string" && /^(\d{4}-\d{2}-\d{2})[T ]([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d)(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/i.exec(value);
  if (!match) return "时间未知";
  const [, day, hour, minute, second = "00", zone = "Z"] = match;
  const date = new Date(day + "T" + hour + ":" + minute + ":" + second + zone);
  const calendarDay = new Date(day);
  if (!Number.isFinite(date.getTime()) || !Number.isFinite(calendarDay.getTime()) ||
      calendarDay.toISOString().slice(0,10) !== day) return "时间未知";
  const two = n => String(n).padStart(2, "0");
  return [date.getFullYear(), two(date.getMonth()+1), two(date.getDate())].join("-") + " " +
    two(date.getHours()) + ":" + two(date.getMinutes());
}

function renderHistory() {
  const history = $("history");
  history.replaceChildren();
  if (!sessions.length) history.append(element("span", "暂无历史对话", "muted"));
  for (const item of sessions) {
    const button = element("button", item.title || "新对话");
    button.title = item.title || "新对话";
    if (sessionId === item.session_id) button.setAttribute("aria-current", "page");
    const timestamp = element("small", localTimestamp(item.updated_at));
    timestamp.title = "设备本地时间";
    button.append(timestamp);
    button.onclick = () => {
      drawer(false);
      run("正在读取历史…", () => restore(item.session_id));
    };
    history.append(button);
  }
}

function remember() {
  try {
    sessionStorage.setItem("v55-context", JSON.stringify({project:project.project_id, sessionId}));
  } catch { /* 浏览器禁用存储时仍可手动恢复。 */ }
}

function showSession(id, turns = []) {
  sessionId = id;
  tableLayout.disconnect();
  $("turns").replaceChildren();
  $("welcome").hidden = Boolean(turns.length);
  for (const {message, result} of turns) showResult(question(message), result, message);
  input.value = "";
  input.style.height = "";
  $("send").disabled = true;
  renderHistory();
  remember();
  $("feed").scrollTop = 0;
  $("turns").lastElementChild?.scrollIntoView({block:"start"});
}

async function readSession(id, projectId) {
  const data = await api("/sessions/" + encodeURIComponent(id));
  if (data.project_id !== projectId || data.session_id !== id) throw new Error("对话与当前项目不符，请刷新。");
  return data.turns;
}

async function restore(id) {
  showSession(id, await readSession(id, project.project_id));
}

async function listSessions(id) {
  return (await api("/sessions?project_id=" + encodeURIComponent(id))).sessions.filter(s => s.project_id === id);
}

function renderProject(p) {
  project = p;
  $("project").replaceChildren(...projects.map(item => new Option(item.display_name, item.project_id)));
  $("project").value = p.project_id;
  $("heading").title = $("heading").textContent = p.display_name;
  const empty = p.project_id === "empty";
  $("stats").textContent = empty ? (offline ? "可试算排期，或导入检测表" : "可直接咨询，或导入检测表") :
    [p.sheet_name, (p.years || []).join("、") || "年份待核", (p.unit_count ?? "未知") + " 条记录"].filter(Boolean).join(" · ");
  $("count").textContent = (p.materials || []).length;
  $("materials").replaceChildren(...(p.materials || []).map(m => element("div", [m.filename, m.kind === "other" ? "" : m.kind].filter(Boolean).join(" · "))));
  $("attach").hidden = empty;
  $("upload").textContent = empty ? "＋ 导入检测表" : "＋ 补充资料";
  const trial = empty && offline;
  $("hint").textContent = trial ? "离线模式支持情景试算。可修改下方示例，或导入检测表核算。" : empty ? "先了解分析方法，或导入项目检测表开始核算。" : "选择一个问题，按项目需要修改后发送。";
  const prompts = trial ? ["A路段大修（原计划2025年1至2月，预算530万元），2025年度到位资金100万元，2026年度维持600万元。给出滚动排期。"] : empty ? ["PCI 和 PQI 有什么区别？", "做路况年度对比，需要准备哪些字段？", "缺少车道信息时，哪些养护判断仍然可做？"] :
    ["按年度和方向汇总检测长度、PCI 均值与缺测数", "逐段列出 PQI、PCI 和两者差值", "对比随件各方案的年度支出和可用余额，标明超限年份"];
  $("prompts").replaceChildren(...prompts.map(text => {
    const button = element("button", text);
    button.onclick = () => usePrompt(text);
    return button;
  }));
}

async function choose(p, id, available = projects) {
  const next = await listSessions(p.project_id);
  const selected = id && next.some(s => s.session_id === id) ? id : null;
  let turns;
  try {
    turns = selected ? await readSession(selected, p.project_id) : [];
  } catch (error) {
    if (!project) {
      projects = available;
      sessions = next;
      renderProject(p);
      renderHistory();
    }
    throw error;
  }
  projects = available;
  sessions = next;
  renderProject(p);
  showSession(selected, turns);
}

async function health() {
  let data;
  try {
    data = await api("/health");
  } catch (error) {
    $("mode").textContent = "连接异常";
    throw error;
  }
  offline = data.mode === "offline";
  uploadLimits = data.upload_limits_mib;
  $("mode").textContent = offline ? "本地离线" :
    [data.model || "Qwen", data.remaining_calls == null ? "" : "剩余 " + data.remaining_calls + " 次"].filter(Boolean).join(" · ");
  $("mode").title = data.version || "V5.5";
}

async function load() {
  let saved = {};
  try { saved = JSON.parse(sessionStorage.getItem("v55-context")) || {}; } catch { /* 忽略失效记录 */ }
  if (project) saved = {project:project.project_id, sessionId};
  const draft = input.value;
  const [, data] = await Promise.all([health(), api("/projects")]);
  const next = data.projects.find(p => p.project_id === saved.project) || data.projects[0];
  if (!next) throw new Error("暂无可用项目，请导入检测表。");
  await choose(next, saved.sessionId, data.projects);
  if (draft && saved.project === project.project_id && saved.sessionId === sessionId) usePrompt(draft);
}

$("project").onchange = () => {
  const next = projects.find(p => p.project_id === $("project").value);
  $("project").value = project.project_id;
  drawer(false);
  run("正在切换项目…", () => choose(next));
};
$("refresh").onclick = () => { drawer(false); run("正在刷新…", load); };
$("new").onclick = () => { drawer(false); showSession(null); notice(""); input.focus(); };
$("menu").onclick = () => drawer(true);
$("shade").onclick = $("close").onclick = () => drawer(false);
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && !dialog.open && !$("shade").hidden) drawer(false);
});
matchMedia("(max-width:800px)").onchange = () => drawer(false);

input.oninput = () => {
  input.style.height = "";
  input.style.height = input.scrollHeight + "px";
  $("send").disabled = busy || !project || !input.value.trim();
};
input.onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
};
$("composer").onsubmit = event => {
  event.preventDefault();
  const message = input.value.trim();
  if (!message || !project || busy) return;
  run("正在处理，完成后可查看依据和回执…", async () => {
    if (!sessionId) {
      const data = await api("/sessions", {project_id:project.project_id});
      if (!data.session_id || data.project_id !== project.project_id) throw new Error("创建对话失败，请刷新。");
      sessionId = data.session_id;
      remember();
    }
    const turn = question(message);
    $("feed").scrollTop = $("feed").scrollHeight;
    let result;
    try {
      result = await api("/sessions/" + encodeURIComponent(sessionId) + "/chat", {message});
    } catch (error) {
      turn.remove();
      $("welcome").hidden = Boolean($("turns").childElementCount);
      throw error;
    }
    showResult(turn, result, message);
    input.value = "";
    input.style.height = "";
    turn.scrollIntoView({block:"start"});
    try {
      sessions = await listSessions(project.project_id);
      renderHistory();
      await health();
    } catch {
      return "结果已收到。历史或额度更新失败，请稍后刷新。";
    }
  });
};

function openImport(material) {
  const limit = material ? uploadLimits?.material : uploadLimits?.project;
  if (!Number.isSafeInteger(limit) || limit <= 0) {
    notice("未读取到上传限制，请重启工作台并刷新页面。", true);
    return;
  }
  drawer(false);
  $("importForm").reset();
  $("fields").disabled = $("fields").hidden = material;
  $("dialogTitle").textContent = material ? "补充资料 · " + project.display_name : "导入检测表并新建项目";
  $("file").accept = material ? ".md,.txt,.pdf,.docx" : ".csv,.xlsx";
  $("format").textContent = (material ? "MD、TXT、PDF 或 DOCX" : "CSV 或 XLSX") + `，最多 ${limit} MiB`;
  $("error").textContent = "";
  dialog.showModal();
}
$("import").onclick = () => openImport(false);
$("attach").onclick = () => openImport(true);
$("upload").onclick = () => openImport(project.project_id !== "empty");
$("cancel").onclick = () => dialog.close();
dialog.onclose = () => { if ($("error").textContent) notice(""); };
dialog.oncancel = e => { if (busy) e.preventDefault(); };
$("importForm").onsubmit = event => {
  event.preventDefault();
  const material = $("fields").disabled;
  const body = new FormData(event.currentTarget);
  run("正在导入…", async () => {
    const file = body.get("file");
    const limit = material ? uploadLimits.material : uploadLimits.project;
    if (file.size > limit * 1024 ** 2) throw new Error(`文件超过 ${limit} MiB，请拆分后导入。`);
    if (!material) {
      if (!body.get("display_name").trim()) throw new Error("请填写项目名称。");
      if (!body.get("sheet_name").trim()) body.delete("sheet_name");
    }
    const path = material ? "/projects/" + encodeURIComponent(project.project_id) + "/materials" : "/projects";
    const updated = await api(path, body);
    if (!updated.project_id || (material && updated.project_id !== project.project_id)) throw new Error("返回项目不一致，请刷新。");
    projects = [updated, ...projects.filter(p => p.project_id !== updated.project_id)];
    dialog.close();
    renderProject(updated);
    if (!material) {
      sessions = [];
      showSession(null);
    }
    $("files").open = material;
    return material ? "资料已加入当前项目，可继续提问。" : "检测表已导入，可开始核算。";
  });
};

// Fixed, synthetic files stay in the browser. Never embed active project values.
function sampleDownload(id, type, text) {
  $(id).href = URL.createObjectURL(new Blob([text], {type:type + ";charset=utf-8"}));
}
sampleDownload("sampleCsv", "text/csv", `\uFEFF行号,年份,管理段,路线,方向,车道,起点m,终点m,长度m,路面,PCI,PQI
1,2025,示例段,S08,上行,1,0,100,100,沥青,82,85
2,2025,示例段,S08,上行,1,100,200,100,沥青,78,81
3,2025,示例段,S08,上行,1,200,300,100,沥青,71,75
`);
sampleDownload("sampleSheet", "text/markdown", `# 合成示例 · 候选工作单
以下方案互斥，经费上限50万元。覆盖面积和工时均为假设值。

|代号|候选工作|行号|资源·经费(万元)|效果·覆盖面积(㎡)|负担·工时(小时)|
|---|---|---|---|---|---|
|A|第一段修补|1|25|120|8|
|B|第二段修补|2|45|220|12|
|C|第三段修补|3|60|260|16|
`);

$("examples").onclick = () => {
  const reason = !project || project.project_id === "empty" || !project.materials?.length
    ? "请先导入示例检测表并补充工作单。"
    : input.value.trim() ? "输入框已有草稿，可手动复制上方问题。" : "";
  $("guideHint").textContent = reason;
  $("tryExample").disabled = Boolean(reason);
  $("guide").showModal();
};
$("closeGuide").onclick = () => $("guide").close();
$("tryExample").onclick = () => {
  $("guide").close();
  usePrompt($("sampleQuestion").textContent);
};

run("正在读取项目…", load);
