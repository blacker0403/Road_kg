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
let uploadLimits, multiSource = false, archived = false;
let importCheck = false, adviceLimit = 0, autoAvailable = false, liveSteps = false;

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value != null) node.textContent = String(value);
  if (className) node.className = className;
  return node;
}

async function api(path, body, onStep) {
  const importing = path.startsWith("/imports");
  const options = {cache:"no-store", redirect:"error", signal:AbortSignal.timeout(importing ? 900000 : 180000)};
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
    if (importing) throw new Error(path === "/imports/commit" ? "未收到导入结果，请先刷新项目核对，避免重复提交。" : "未收到文件处理结果，请检查本地连接后重试。");
    throw new Error(error.name === "TimeoutError" ? "等待超时，请刷新历史核对是否已完成。" : "无法连接本地服务，请检查连接后刷新。");
  }
  if (onStep && response.ok) return readRun(response, onStep);
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const error = new Error(typeof data?.detail === "string" ? data.detail : "服务响应异常（" + response.status + "），请刷新后重试。");
    error.status = response.status;
    throw error;
  }
  return data;
}

// The one POST owns the run. A disconnect may occur after commit, so never auto-resubmit.
async function readRun(response, onStep) {
  const lost = "未收到完整答复，请先刷新历史记录，避免重复执行。";
  if (!response.body || !response.headers.get("content-type")?.startsWith("application/x-ndjson")) throw new Error(lost);
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const chunk = await reader.read().catch(()=>{ throw new Error(lost); });
      buffer += decoder.decode(chunk.value || new Uint8Array(), {stream:!chunk.done});
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        let event;
        try { event = JSON.parse(line); } catch { throw new Error(lost); }
        if (event?.type === "error") throw new Error(typeof event.detail === "string" ? event.detail : lost);
        if (event?.type === "result" && typeof event.result?.answer === "string") return event.result;
        if (event?.type !== "step" || !Number.isSafeInteger(event.step?.seq) || event.step.seq<1) throw new Error(lost);
        onStep(event.step);
      }
      if (chunk.done) throw new Error(lost);
    }
  } finally { reader.releaseLock(); }
}

function notice(text, error = false) {
  $("status").className = error ? "error" : "";
  $("status").textContent = text;
}

function lock(value) {
  busy = value;
  for (const id of ["project", "new", "upload", "attach", "send", "sources", "append", "restart"]) $(id).disabled = busy || !project;
  for (const id of ["import", "refresh", "cancel", "examples"]) $(id).disabled = busy;
  $("importBody").inert = busy;
  if (dialog.open) updateSelection();
  $("history").inert = $("prompts").inert = $("turns").inert = busy;
  input.readOnly = busy;
  $("send").disabled ||= archived || !input.value.trim();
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
      $("error").focus();
    }
  } finally {
    $("progress").hidden = true;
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
  if (columns.includes("核查结果") && columns.includes("相邻年可比PCI对数")) {
    first = ["核查项","核查结果","层级","检测年份","原文件","工作表","指标","有效数","缺测或不可用数","零值数"];
  } else if (columns.includes("处理类型") && columns.includes("来源定位")) {
    first = ["处理类型","字段","原值","说明","原文件","工作表","文件物理行号","年份","行号"];
  } else if (columns.includes("实测对照") && columns.includes("推演减实测分")) {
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
        if (["核查结果","未核字段","复核办法","用户补充待核","条件判断","核验路径","寿期核验","基准核验","现场核对","待补或复核","复测范围","对照布点","执行条件","暂记处理","补调处理","次年动作","取舍依据","待补项","核验条件","排查步骤","提前条件","偏差风险","应核原件"].includes(field)) cell.classList.add("auditText");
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

function modelStatus(result) {
  const parts = [result.model_used ? "模型参与" : "本地处理"];
  if (Number.isInteger(result.model_calls)) parts.push("模型调用 " + result.model_calls + " 次");
  if (result.thinking_requested === true) parts.push("已请求思考");
  if (result.thinking_requested === false && result.model_calls > 0) parts.push("未请求思考");
  if (Number.isInteger(result.reasoning_tokens)) parts.push("推理用量 " + result.reasoning_tokens + " tokens");
  else if (result.thinking_requested) parts.push("推理用量未返回");
  return parts.join(" · ");
}

function actionLog(actions) {
  const statuses = new Map([["ok","已完成"],["fallback","已回退"],["failed","失败"],["reused","已复用"]]);
  const log = element("ol", null, "actionLog");
  log.setAttribute("aria-label", "本轮执行动作");
  for (const action of actions) {
    const item = element("li");
    const origin = action.origin === "model" ? "模型选用" :
      action.origin === "local" ? (action.status === "fallback" ? "本地兜底" : "本地执行") : "来源未记录";
    const heading = element("div", null, "actionHeading");
    heading.append(element("span", origin), element("strong", action.title || action.tool),
      element("span", statuses.get(action.status) || "状态未知", ["fallback","failed"].includes(action.status) ? "pending" : ""));
    item.append(heading);
    if (action.summary) item.append(element("div", action.summary, "muted"));
    if (action.tool && action.title) item.title = action.tool;
    log.append(item);
  }
  return log;
}

function showResult(turn, result, message) {
  const ok = result.delivery_status === "delivered";
  const warnings = new Set((result.warnings || []).filter(w => typeof w === "string" && w.trim()));
  const answer = answerText(result.answer, warnings);
  turn.append(element("span", statusNames.get(result.delivery_status) || "状态未知", ok ? "badge" : "badge pending"),
    element("span", modelStatus(result), "meta"));
  if (result.actions?.length) turn.append(actionLog(result.actions));
  turn.append(answer);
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
  if (!ok && !archived) {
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

function outdated(version) {
  return version != null && project.data_version != null && project.data_version !== version;
}

function renderHistory() {
  const history = $("history");
  history.replaceChildren();
  if (!sessions.length) history.append(element("span", "暂无历史对话", "muted"));
  for (const item of sessions) {
    const button = element("button", item.title || "新对话");
    button.title = item.title || "新对话";
    if (sessionId === item.session_id) button.setAttribute("aria-current", "page");
    const timestamp = element("small", localTimestamp(item.updated_at) + (outdated(item.data_version) ? " · 旧版" : ""));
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

function showSession(id, data = {}) {
  sessionId = id;
  const turns = data.turns || [];
  archived = Boolean(id && outdated(data.data_version ?? sessions.find(s => s.session_id === id)?.data_version));
  $("composer").hidden = archived;
  $("archived").hidden = !archived;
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
  return data;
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
  const count = p.sources?.length || 0;
  $("dataActions").hidden = empty || (!count && !multiSource);
  $("sources").hidden = !count;
  $("sources").textContent = "查看原表（" + count + "）";
  $("append").hidden = $("moreData").hidden = !multiSource || p.data_version == null;
  $("stats").textContent = empty ? (offline ? "可试算排期，或导入检测表" : "可直接咨询，或导入检测表") :
    [count ? null : p.sheet_name, (p.years || []).join("、") || "年份待核", (p.unit_count ?? "未知") + " 条记录"].filter(Boolean).join(" · ");
  if (!empty && p.quality) $("stats").append(element("div", qualityText(p.quality), p.quality.conflicts ? "pending" : ""));
  $("count").textContent = (p.materials || []).length;
  $("materials").replaceChildren(...(p.materials || []).map(m => element("div", [m.filename, m.kind === "other" ? "" : m.kind].filter(Boolean).join(" · "))));
  $("attach").hidden = empty;
  $("upload").textContent = empty ? "＋ 导入检测表" : "＋ 补充资料";
  const trial = empty && offline;
  $("hint").textContent = trial ? "离线模式支持情景试算。可修改下方示例，或导入检测表核算。" : empty ? "先了解分析方法，或导入项目检测表开始核算。" :
    count > 1 ? "当前项目已汇集 " + count + " 张检测表，可按年份、路线或方向联合核查。" : "选择一个问题，按项目需要修改后发送。";
  const prompts = trial ? ["A路段大修（原计划2025年1至2月，预算530万元），2025年度到位资金100万元，2026年度维持600万元。给出滚动排期。"] : empty ? ["PCI 和 PQI 有什么区别？", "做路况年度对比，需要准备哪些字段？", "缺少车道信息时，哪些养护判断仍然可做？"] :
    ["按年度和方向汇总检测长度、PCI 均值与缺测数", "逐段列出 PQI、PCI 和两者差值", "盘点当前项目的原始检测资料，还缺什么？", "当前数据能否支持五年养护规划？", "对比随件各方案的年度支出和可用余额，标明超限年份"];
  $("prompts").replaceChildren(...prompts.map(text => {
    const button = element("button", text);
    button.onclick = () => usePrompt(text);
    return button;
  }));
}

async function choose(p, id, available = projects) {
  const next = await listSessions(p.project_id);
  const selected = id && next.some(s => s.session_id === id) ? id : null;
  let data;
  try {
    if (selected) data = await readSession(selected, p.project_id);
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
  showSession(selected, data);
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
  multiSource = Boolean(data.multi_source);
  liveSteps = Boolean(data.live_steps);
  importCheck = Boolean(data.import_check);
  adviceLimit = !offline && data.import_agent && Number.isSafeInteger(data.advice_columns) ? data.advice_columns : 0;
  autoAvailable = Boolean(adviceLimit && data.auto_analysis && importCheck);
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
  if (!archived && draft && saved.project === project.project_id && saved.sessionId === sessionId) usePrompt(draft);
}

$("project").onchange = () => {
  const next = projects.find(p => p.project_id === $("project").value);
  $("project").value = project.project_id;
  drawer(false);
  run("正在切换项目…", () => choose(next));
};
$("refresh").onclick = () => { drawer(false); run("正在刷新…", load); };
$("new").onclick = $("restart").onclick = () => { drawer(false); showSession(null); notice(""); input.focus(); };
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
  if (!message || !project || busy || archived) return;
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

function qualityText(q) {
  return "原始 " + q.input_rows + " 行 · 重复 " + q.duplicates + " 行 · 冲突 " + q.conflicts + " 项" +
    (q.pending ? " · 待核 " + q.pending + " 行" : "");
}

function showSources() {
  const filter = $("sourceFilter").value.trim().toLowerCase();
  const rows = [];
  for (const s of project.sources) {
    const name = s.filename + (s.sheet_name ? " / " + s.sheet_name : "");
    const years = s.years?.join("、") || "年份待核";
    if (![name, years, s.source_id, s.sha256].join(" ").toLowerCase().includes(filter)) continue;
    const block = element("details");
    const head = element("summary", name);
    head.append(element("span", [years, s.row_count + " 行", s.stake_unit && "桩号单位 " + s.stake_unit].filter(Boolean).join(" · "), "muted"));
    block.append(head, element("div", "来源编号 " + s.source_id));
    if (s.header_rows > 1) block.append(element("div", "表头 " + s.header_rows + " 行，数据从第 " + (s.header_rows + 1) + " 行开始"));
    block.append(element("div", "SHA-256 " + s.sha256));
    rows.push(block);
  }
  $("sourceList").replaceChildren(...(rows.length ? rows : [element("p", "未找到匹配的检测表。", "muted")]));
  $("sourceCount").textContent = "显示 " + rows.length + " / " + project.sources.length + " 张表";
}
$("sources").onclick = () => {
  $("coverage").textContent = [project.display_name, project.unit_count + " 条可用记录",
    project.quality && qualityText(project.quality)].filter(Boolean).join(" · ");
  $("sourceFilter").value = "";
  showSources();
  $("sourceDialog").showModal();
};
$("sourceFilter").oninput = showSources;
$("closeSources").onclick = () => $("sourceDialog").close();
$("moreData").onclick = () => { $("sourceDialog").close(); openImport("append"); };

let importMode, uploads = [];
const sheets = () => uploads.flatMap(upload => upload.rows);
const selectedSheets = () => sheets().filter(row => row.checkbox.checked);
const missingUnits = () => selectedSheets().filter(row => !row.section.hidden && !row.unit.value);
const automatic = () => !$("analysisMode").hidden && $("autoAnalyze").checked;

function filterSheets() {
  const filter = $("sheetFilter");
  filter.hidden = $("previews").querySelectorAll(".sheetRow").length < 7;
  if (filter.hidden) filter.value = "";
  const needle = filter.value.trim().toLowerCase();
  for (const upload of uploads) {
    const matchFile = upload.file.name.toLowerCase().includes(needle);
    const sections = [...upload.node.querySelectorAll(".sheetRow")];
    for (const section of sections) {
      section.hidden = !matchFile && !section.querySelector(".sheetName").textContent.toLowerCase().includes(needle);
    }
    upload.node.hidden = sections.length > 0 && sections.every(s => s.hidden);
  }
  $("noSheets").hidden = !needle || uploads.some(u => !u.node.hidden);
  $("selectAll").textContent = needle ? "全选当前" : "全选";
  $("selectNone").textContent = needle ? "取消当前" : "取消全选";
}
$("sheetFilter").oninput = () => { filterSheets(); updateSelection(); };
$("sheetFilter").onkeydown = event => { if (event.key === "Enter") event.preventDefault(); };

function updateSelection() {
  const material = importMode === "material";
  const available = sheets();
  const selected = selectedSheets();
  const failures = uploads.filter(upload => !upload.id).length;
  $("sheetTools").hidden = !available.length;
  const missing = missingUnits().length;
  $("batchUnits").hidden = !missing;
  $("unitNotice").textContent = "";
  $("unitScope").textContent = ($("sheetFilter").value.trim() ? "仅筛选结果中" : "") +
    "已勾选的 " + missing + " 张表缺桩号单位，统一填为";
  $("selection").textContent = material ? "" : [
    selected.length + " / " + available.length + " 张表" + ($("sheetFilter").value ? "（全部）" : ""),
    failures ? failures + " 个文件待处理" : ""
  ].filter(Boolean).join(" · ");
  $("confirm").textContent = material ? "加入资料" : importMode === "append" ? "确认追加" : "创建项目";
  $("confirm").disabled = busy || (!material && (!selected.length || Boolean(failures)));
  $("checkImport").hidden = material || !importCheck || !available.length;
  $("checkImport").disabled = $("confirm").disabled;
  if (automatic() && $("checkReport").hidden) $("confirm").disabled = true;
}

for (const [id, value] of [["fillMetres","m"], ["fillKm","km"]]) $(id).onclick = () => {
  const rows = missingUnits();
  for (const row of rows) {
    row.unit.value = value;
    row.explicitUnit = true;
  }
  invalidateCheck();
  updateSelection();
  $("unitNotice").textContent = "已为 " + rows.length + " 张表补入" + (value === "m" ? "米" : "公里") + "，已有单位保持不变。";
};

function progress(text) {
  $("progress").hidden = false;
  $("progress").querySelector("span").textContent = text;
}

function openImport(mode) {
  const material = mode === "material", append = mode === "append";
  const limit = material ? uploadLimits?.material : uploadLimits?.project;
  if (!material && !multiSource) {
    drawer(false);
    notice("当前服务尚不支持多表导入，请启动新版 V5.5 工作台后刷新页面。", true);
    return;
  }
  if (!Number.isSafeInteger(limit) || limit <= 0) {
    drawer(false);
    notice("未读取到上传限制，请重启工作台并刷新页面。", true);
    return;
  }
  drawer(false);
  importMode = mode;
  uploads = [];
  invalidateCheck();
  $("previews").replaceChildren();
  $("importForm").reset();
  $("analysisMode").hidden = material || !autoAvailable;
  $("analysisStatus").hidden = true;
  $("analysisStatus").textContent = "";
  filterSheets();
  dialog.classList.toggle("batchImport", !material);
  $("nameField").hidden = $("displayName").disabled = material || append;
  $("displayName").required = !material && !append;
  $("appendHint").hidden = !append;
  $("appendHint").textContent = append ? "追加到「" + project.display_name + "」。保留原有检测表和历史对话，追加后用新对话核算。" : "";
  $("dialogTitle").textContent = material ? "补充资料 · " + project.display_name : append ? "追加检测表" : "导入检测表并新建项目";
  $("file").accept = material ? ".md,.txt,.pdf,.docx" : ".csv,.xlsx";
  $("file").required = material;
  $("file").multiple = !material;
  $("format").textContent = material ? "MD、TXT、PDF 或 DOCX，最多 " + limit + " MiB" :
    "可多选 CSV、XLSX，每个文件最多 " + limit + " MiB。选择后自动识别，可继续添加。";
  $("batch").hidden = material;
  $("error").textContent = "";
  updateSelection();
  dialog.showModal();
  $("importBody").scrollTop = 0;
}
$("import").onclick = () => openImport("create");
$("append").onclick = () => openImport("append");
$("attach").onclick = () => openImport("material");
$("upload").onclick = () => openImport(project.project_id === "empty" ? "create" : "material");

async function discard(ids) {
  if (ids.length) await api("/imports/discard", {upload_ids:ids});
}

function cancelImport() {
  if (busy) return;
  const ids = uploads.map(u => u.id).filter(Boolean);
  dialog.close();
  uploads = [];
  invalidateCheck();
  $("previews").replaceChildren();
  $("file").value = "";
  notice("");
  discard(ids).catch(() => notice("已取消导入，部分临时文件未能清理。", true));
}
$("cancel").onclick = cancelImport;
dialog.oncancel = e => { e.preventDefault(); cancelImport(); };

function action(label, handler) {
  const button = element("button", label, "link");
  button.type = "button";
  button.onclick = handler;
  return button;
}

function syncYear(row) {
  const {sheet, year, changes} = row;
  const fromData = sheet.year_from_data || Object.values(changes).includes("as_of_year");
  year.hidden = Boolean(fromData);
  row.yearNote.hidden = !fromData;
  if (!row.explicitUnit) {
    const unknownScale = Object.entries(changes).some(([column,field]) =>
      ["start_m","end_m","segment_length_m"].includes(field) && sheet.candidates?.[column]!=="桩号");
    row.unit.value = unknownScale ? "" : (sheet.stake_unit || "");
    row.unit.options[0].disabled = Boolean(row.unit.value);
  }
}

// The browser chooses headings only. The server reopens the ticket to derive types and allowed fields.
function buildAdvice(row, target) {
  const panel = element("div",null,"adviceBox");
  const list = element("div",null,"adviceChoices"), output = element("div",null,"adviceResult");
  const choices = new Map();
  const selected = () => [...choices].filter(([,box])=>box.checked && !box.disabled).map(([name])=>name);
  const ask = action("让 Qwen 建议映射", () => run("正在核对列名…",async () => {
    const columns = selected();
    if (!columns.length || columns.length > adviceLimit) throw new Error("请核对勾选的列名。");
    output.replaceChildren();
    progress("内网 Qwen 正在核对 " + columns.length + " 个列名…");
    let data;
    try {
      data = await api("/imports/advice",{upload_id:row.upload.id,sheet_name:row.sheet.sheet_name,columns});
    } finally {
      await health().catch(()=>{});
    }
    const usage = data.reasoning_tokens == null ? "未返回推理用量" : "推理用量 " + data.reasoning_tokens + " tokens";
    output.append(element("div","已调用 Qwen " + data.model_calls + " 次 · " + usage,"muted"));
    showSuggestions(row,output,data,columns);
    output.scrollIntoView({block:"nearest"});
    return "映射建议已返回，等待确认。";
  }));
  for (const [name,kind] of Object.entries(row.sheet.candidates)) {
    const label = element("label",name + " · " + kind), box = element("input");
    box.type = "checkbox";
    box.setAttribute("aria-label","分析列名 " + name);
    box.onchange = () => row.refreshAdvice();
    choices.set(name,box);
    label.prepend(box);
    list.append(label);
  }
  row.refreshAdvice = () => {
    for (const [name,box] of choices) {
      box.disabled = Object.hasOwn(row.changes,name);
      if (box.disabled) box.checked = false;
    }
    const n = selected().length;
    ask.disabled = n===0 || n>adviceLimit;
    count.textContent = "已选 " + n + " / " + adviceLimit + " 列";
  };
  const count = element("span",null,"muted"), buttons = element("div",null,"row");
  buttons.append(count,ask);
  output.setAttribute("aria-live","polite");
  panel.append(element("strong","导入助手"),element("p","仅将勾选的列名和抽样类型发给内网 Qwen，每次占 1 次额度。请勿勾选敏感列名。单元格值、文件名和表名留在本机。"),
    list,buttons,output);
  row.refreshAdvice();
  target.append(panel);
}

function showSuggestions(row,output,data,columns) {
  const labels = new Map(row.fields.map(f=>[f.value,f.label]));
  for (const name of columns) {
    const key = data.suggestions[name];
    const line = element("div",null,"row suggestion");
    if (!Object.hasOwn(data.suggestions,name) || !labels.has(key)) {
      line.append(element("span",name + "　含义待确认，请手动匹配。","pending"));
    } else {
      const copy = element("span",name + " → " + labels.get(key));
      const use = action("采用",()=>{});
      line.append(copy,use);
      const same = sheets().filter(other => other!==row && sameLayout(row,other) && canMap(other,name,key));
      let also;
      if (same.length) {
        also = element("input");
        also.type = "checkbox";
        const label = element("label","同时用于另 " + same.length + " 张同格式表");
        label.prepend(also);
        line.insertBefore(label,use);
      }
      let applied = [];
      use.onclick = () => {
        if (applied.length) {
          for (const other of applied) {
            if (other.changes[name]===key) setProposal(other,name,null);
          }
          applied = [];
          use.textContent = "采用";
          if (also) also.disabled = false;
          copy.textContent = name + " → " + labels.get(key);
        } else {
          if (!canMap(row,name,key)) {
            copy.textContent = name + " 已手动调整或目标已使用，请核对当前映射。";
            return;
          }
          applied = [row,...(also?.checked ? same.filter(other=>other.section.isConnected &&
            canMap(other,name,key)) : [])];
          for (const other of applied) setProposal(other,name,key);
          if (also) also.disabled = true;
          copy.textContent = name + " → " + labels.get(key) + " · 已采用 " + applied.length + " 张";
          use.textContent = "撤销";
        }
        invalidateCheck();
        updateSelection();
      };
    }
    output.append(line);
  }
  output.append(element("div","采用后请核对工作表勾选、桩号单位和检测年份，再做清洗预检。","muted"));
}

function summarizeAnalysis() {
  const rows = sheets().filter(r=>r.analysisResult);
  const status = $("analysisStatus");
  status.hidden = !rows.length;
  if (!rows.length) return;
  const local = rows.filter(r=>r.analysisResult.error).length;
  const formats = new Set(rows.filter(r=>!r.analysisResult.error).map(r=>r.layoutKey)).size;
  status.textContent = "已分析 " + rows.length + " 张表 · Qwen 核对 " + formats + " 种格式" +
    (local ? " · " + local + " 张仅完成本机识别" : "") + "。请核对勾选和映射，清洗预检通过后确认导入。";
}

function displayAnalysis(row, result, reused) {
  row.analysisResult = result;
  const output = row.analysis;
  output.replaceChildren();
  if (result.error) {
    output.append(element("div","本机识别 · " + result.error,"pending"));
    return;
  }
  const usage = result.reasoning_tokens==null ? "" : " · 推理用量 " + result.reasoning_tokens + " tokens";
  output.append(element("strong",result.role),element("span",reused ? "复用同格式分析" : "Qwen 分析 1 次" + usage,"muted"),
    element("div",result.review));
  const names = [...Object.keys(result.suggestions), ...result.unresolved];
  if (names.length) showSuggestions(row,output,result,names);
}

async function analyzeBatch() {
  if (!automatic()) return;
  const byFormat = new Map(), pending = [];
  for (const row of sheets()) {
    if (row.analysisResult) byFormat.set(row.layoutKey,row.analysisResult);
    else pending.push(row);
  }
  const count = new Set(pending.filter(r=>!byFormat.has(r.layoutKey)).map(r=>r.layoutKey)).size;
  let index = 0, unavailable = false;
  for (const row of pending) {
    const reused = byFormat.has(row.layoutKey);
    if (!reused) {
      progress("导入助手正在分析第 " + (++index) + " / " + count + " 种表格格式…");
      let result;
      if (unavailable) result = {error:"本批内网分析未完成，仍可核对字段并手动导入。"};
      else {
        try {
          result = await api("/imports/analyze",{upload_id:row.upload.id,sheet_name:row.sheet.sheet_name});
        } catch (error) {
          result = {error:error.message};
          // An invalid suggestion concerns one layout only. A disconnected or
          // exhausted model must not burn another attempt on every remaining format.
          unavailable = !error.status || [409,429,503].includes(error.status);
        }
      }
      byFormat.set(row.layoutKey,result);
    }
    displayAnalysis(row,byFormat.get(row.layoutKey),reused);
  }
  if (count) await health().catch(()=>{});
  summarizeAnalysis();
  const selected = selectedSheets();
  if (selected.length && uploads.every(u=>u.id) &&
      selected.every(r=>r.unit.value && (r.year.hidden || /^(19|20)\d{2}$/.test(r.year.value.trim())))) {
    await checkImport();
  }
}

$("autoAnalyze").onchange = () => {
  updateSelection();
  if (automatic() && sheets().length) run("正在分析表格…",analyzeBatch);
};

function sameLayout(a,b) {
  return a.layoutKey===b.layoutKey;
}

function canMap(row,name,key) {
  return !Object.hasOwn(row.changes,name) && !Object.values(row.sheet.mapping).includes(key) &&
    !Object.values(row.changes).includes(key) && !(key==="as_of_year" && row.sheet.year_from_data);
}

function setProposal(row,name,key) {
  if (key) row.changes[name] = key;
  else delete row.changes[name];
  const select = row.selects.get(name);
  if (select) select.value = key || "__raw";
  syncYear(row);
  row.refreshAdvice?.();
}

function invalidateCheck() {
  $("checkReport").hidden = true;
  $("checkReport").replaceChildren();
  if (dialog.open && automatic()) $("confirm").disabled = true;
}
$("previews").addEventListener("input",event=>{
  if (!event.target.closest(".adviceBox, .autoAdvice")) invalidateCheck();
});

function importBatch() {
  const target = importMode==="append" ? {project_id:project.project_id,expected_version:project.data_version} : {};
  return {...target,sources:selectedSheets().map(sourceSpec)};
}

$("checkImport").onclick = () => run("正在本机预检…",checkImport);

async function checkImport() {
  invalidateCheck();
  const request = importBatch();
  progress("正在本机核对所选表和已有记录，原件与项目保持不变…");
  const data = await api("/imports/check",request);
  const panel = $("checkReport"), q = data.quality;
  panel.append(element("strong","本机清洗预检 · 尚未导入"));
  panel.append(element("div",data.source_count + " 张表 · " + q.input_rows + " 条输入 → " + q.output_rows +
    " 条归并结果，含 " + data.matched + " 条检测记录。"));
  panel.append(element("div","合并减少 " + q.merged_rows + " 条，其中完全重复 " + q.duplicates +
    " 条。冲突 " + q.conflicts + " 项，待核 " + q.pending + " 条。"));
  const years = data.years.join("、") || "未确定";
  panel.append(element("div","检测年份 " + years + " · 同址相邻年 PCI 可比 " + data.comparisons + " 对"));
  if (data.unlocated) panel.append(element("div",data.unlocated + " 条定位或年份不足，无法用于同址比较。","pending"));
  if (data.formula_missing) panel.append(element("div",data.formula_missing + " 条记录含不可用的公式结果，请核对原件。","pending"));
  for (const warning of data.warnings) panel.append(element("div",warning,"pending"));
  if (data.conflict_examples?.length) {
    const conflicts = element("details");
    conflicts.append(element("summary","查看冲突位置示例（每项最多 5 个来源）"));
    const names = importMode==="append" ? (project.sources || []).map(s=>[s.filename,s.sheet_name]) : [];
    names.push(...selectedSheets().map(r=>[r.upload.file.name,r.sheet.sheet_name]));
    for (const conflict of data.conflict_examples) {
      const positions = conflict.locations.map(([id,n])=>{
        const location = names[Number(id.slice(1))-1];
        return (location ? location.filter(Boolean).join(" / ") : id) + " 第 " + n + " 行";
      });
      conflicts.append(element("div",conflict.field + "　" + positions.join("、")));
    }
    panel.append(conflicts);
  }
  const details = element("details");
  details.append(element("summary","核对指标的有效值、零值和缺测"));
  for (const [name,field] of Object.entries(data.fields)) {
    if ((!field["记录数"] && !field["冲突数"]) || field["缺列数"]===field["记录数"]) continue;
    details.append(element("div",name + "　有效 " + field["有效数"] + "（含零值 " + field["零值数"] +
      "），空白 " + field["空白数"] + "，缺列 " + field["缺列数"] + "，缺测标记 " + field["缺测标记数"] +
      "，不可用 " + field["不可用数"] + "，冲突 " + field["冲突数"]));
  }
  if (details.children.length>1) panel.append(details);
  else panel.append(element("div","未见已匹配的原始检测指标，请核对所选表和字段。","pending"));
  panel.hidden = false;
  $("importBody").scrollTop = 0;
  return "预检完成。确认后才会写入项目。";
}

// Expand only on demand. A workbook may have hundreds of columns in each sheet.
function buildMapping(row, fields, target) {
  const {sheet, changes} = row;
  const rank = key => ["route_id","as_of_year","start_m","end_m","direction_code","lane_code","pci_standard_t","pqi_t"].includes(key?.split("@")[0]) ? 0 : 1;
  const mapping = new Map(Object.entries(sheet.mapping));
  const columns = [...sheet.columns].sort((a,b) => rank(mapping.get(a)) - rank(mapping.get(b)));
  target.append(element("p", "左侧为原列名。未匹配的列保留在原件中，分析只读取支持的字段。选择“忽略此列”可排除该列。", "muted"));
  if (adviceLimit && Object.keys(sheet.candidates || {}).length) buildAdvice(row, target);
  for (const column of columns) {
    const original = mapping.get(column);
    const suffix = original?.match(/@\d{4}$/)?.[0];
    const label = element("label", column);
    const select = element("select");
    select.setAttribute("aria-label", "映射 " + column);
    if (!original) select.add(new Option("保留原列", "__raw"));
    if (original !== "as_of_year" && !suffix) select.add(new Option("忽略此列", ""));
    for (const field of fields) {
      if (original === "as_of_year" && field.value !== original) continue;
      if ((field.value.match(/@\d{4}$/)?.[0]) !== suffix) continue;
      select.add(new Option(field.label, field.value));
    }
    if (original && !Array.from(select.options).some(o => o.value === original)) select.add(new Option(original, original));
    row.selects.set(column,select);
    select.value = changes[column] ?? (original || "__raw");
    select.disabled = original === "as_of_year";
    select.onchange = () => {
      if (select.value === (original || "__raw")) delete changes[column];
      else changes[column] = select.value;
      syncYear(row);
      row.refreshAdvice?.();
      updateSelection();
    };
    label.append(select);
    target.append(label);
  }
}

function renderSheet(upload, sheet, fields) {
  const section = element("section", null, "sheetRow");
  const name = sheet.sheet_name ?? "CSV 数据表";
  const label = element("label", name, "sheetName");
  const checkbox = element("input");
  checkbox.type = "checkbox";
  checkbox.disabled = !sheet.selectable;
  checkbox.checked = Boolean(sheet.selectable && (sheet.recommended ?? !sheet.issues.length));
  checkbox.onchange = updateSelection;
  label.prepend(checkbox);
  section.append(label);
  upload.node.append(section);
  if (sheet.selectable) {
    const unit = element("select"), year = element("input"), yearNote = element("span","取自表内","muted");
    unit.add(new Option("请选择", ""));
    unit.add(new Option("米（m）", "m"));
    unit.add(new Option("千米（km）", "km"));
    unit.value = sheet.stake_unit || "";
    unit.options[0].disabled = Boolean(sheet.stake_unit);
    unit.setAttribute("aria-label", name + " 桩号单位");
    unit.title = "仅用于未标注单位的列，优先使用原表明确标注的单位。";
    year.type = "text";
    year.inputMode = "numeric";
    year.placeholder = "四位年份";
    year.value = sheet.year ?? "";
    year.setAttribute("aria-label", name + " 检测年份");
    const layoutKey = JSON.stringify([sheet.columns,sheet.mapping,sheet.candidates,sheet.header_rows,sheet.stake_unit]);
    const row = {upload, sheet, section, checkbox, unit, year, yearNote, fields, layoutKey,
      changes:Object.create(null), selects:new Map(), analysis:element("div",null,"autoAdvice")};
    unit.onchange = () => { row.explicitUnit = true; updateSelection(); };
    upload.rows.push(row);
    syncYear(row);
    const unitLabel = element("label","桩号单位"), yearLabel = element("label","检测年份");
    unitLabel.append(unit);
    yearLabel.append(year, yearNote);
    const details = element("details", null, "mapping");
    const eligible = Object.keys(sheet.candidates || {}).length;
    const summary = element("summary", "字段映射（" + sheet.columns.length + " 列）" +
      (adviceLimit && eligible ? " · 可请 Qwen 核对 " + eligible + " 列" : ""));
    details.append(summary);
    details.ontoggle = () => {
      if (!details.open || details.childElementCount > 1) return;
      buildMapping(row, fields, details);
    };
    section.append(unitLabel, yearLabel, row.analysis, details);
  } else section.append(element("span", "无法选择", "pending"));
  if (sheet.issues.length) section.append(element("div", "识别提示　" + sheet.issues.join(" "), "pending"));
}

function removeUpload(upload) {
  run("正在移除文件…", async () => {
    if (upload.id) await discard([upload.id]);
    uploads = uploads.filter(u => u !== upload);
    invalidateCheck();
    upload.node.remove();
    filterSheets();
    summarizeAnalysis();
  });
}

async function preview(upload) {
  invalidateCheck();
  const {file, node} = upload;
  const head = element("div", null, "fileHeader row");
  head.append(element("strong", file.name), action("移除", () => removeUpload(upload)));
  node.replaceChildren(head);
  try {
    if (file.size > uploadLimits.project * 1024 ** 2) throw new Error("文件超过 " + uploadLimits.project + " MiB，请拆分后导入。");
    const body = new FormData();
    body.append("file", file);
    const data = await api("/imports", body);
    upload.id = data.upload_id;
    for (const sheet of data.sheets) renderSheet(upload, sheet, data.fields);
    if (!data.sheets.length) node.append(element("p", "没有可导入的工作表。", "pending"));
  } catch (error) {
    const line = element("div", null, "row pending");
    line.append(element("span", error.message), action("重试", () => run("正在重试…", async () => {
      progress("正在重新识别 " + file.name);
      await preview(upload);
      filterSheets();
      await analyzeBatch();
    })));
    node.append(line);
  }
}

$("file").onchange = () => {
  if (importMode === "material" || busy) return;
  const files = [...$("file").files];
  $("file").value = "";
  if (!files.length) return;
  run("正在识别检测表…", async () => {
    $("sheetFilter").value = "";
    for (const [index, file] of files.entries()) {
      progress("正在识别 " + (index + 1) + " / " + files.length + "　" + file.name);
      const upload = {file, rows:[], node:element("div",null,"fileGroup")};
      uploads.push(upload);
      $("previews").append(upload.node);
      await preview(upload);
    }
    filterSheets();
    if (uploads.some(u => !u.id)) $("error").textContent = "部分文件识别失败，请重试或移除后再提交。";
    await analyzeBatch();
  });
};

for (const id of ["selectAll", "selectNone"]) $(id).onclick = () => {
  for (const row of sheets()) if (!row.section.hidden) row.checkbox.checked = id === "selectAll";
  invalidateCheck();
  updateSelection();
};

function sourceSpec(row) {
  const {sheet, upload, unit, year, changes} = row;
  const prefix = [upload.file.name, sheet.sheet_name].filter(Boolean).join(" / ");
  if (!unit.value || (!year.hidden && !/^(19|20)\d{2}$/.test(year.value.trim()))) {
    $("sheetFilter").value = "";
    filterSheets();
    row.section.scrollIntoView({block:"center"});
    throw new Error(prefix + (unit.value ? "　请填写 1900 至 2099 年，或映射表内年份列。" : "　请选择桩号单位。"));
  }
  return {upload_id:upload.id, sheet_name:sheet.sheet_name, stake_unit:unit.value,
    year:year.hidden ? null : Number(year.value), mapping:changes};
}

$("importForm").addEventListener("keydown",event=>{
  if (event.key==="Enter" && event.target.matches("input:not([type=file])")) event.preventDefault();
});
$("importForm").onsubmit = event => {
  event.preventDefault();
  if (busy || $("confirm").disabled) return;
  const material = importMode === "material", append = importMode === "append";
  run("正在导入…", async () => {
    let updated;
    if (material) {
      const file = $("file").files[0];
      if (file.size > uploadLimits.material * 1024 ** 2) throw new Error("文件超过 " + uploadLimits.material + " MiB，请拆分后导入。");
      progress("正在加入资料…");
      updated = await api("/projects/" + encodeURIComponent(project.project_id) + "/materials", new FormData($("importForm")));
    } else {
      const name = $("displayName").value.trim();
      if (!append && !name) throw new Error("请填写项目名称。");
      const batch = importBatch();
      if (!append) batch.display_name = name;
      progress("正在核对并合并 " + batch.sources.length + " 张表，大表可能需要几分钟…");
      updated = await api("/imports/commit", batch);
    }
    if (!updated.project_id || ((append || material) && updated.project_id !== project.project_id)) throw new Error("返回项目不一致，请刷新。");
    const unused = uploads.filter(u => u.id && !u.rows.some(row => row.checkbox.checked)).map(u => u.id);
    uploads = [];
    invalidateCheck();
    $("previews").replaceChildren();
    $("file").value = "";
    projects = [updated, ...projects.filter(p => p.project_id !== updated.project_id)];
    dialog.close();
    renderProject(updated);
    $("files").open = material;
    if (material) return "资料已加入当前项目，可继续提问。";
    if (!append) sessions = [];
    showSession(null);
    discard(unused).catch(() => notice("导入成功，未选文件的临时副本清理失败。", true));
    return append ? "检测表已追加，已开启新对话，可联合核算。" : "检测表已导入，可开始核算。";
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
