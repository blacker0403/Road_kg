// Local-only extension to the existing prediction workspace. No API calls or write actions.
export async function loadPlan(host, buffer, expectedHash) {
  const raw = await crypto.subtle.digest("SHA-256", buffer);
  const hash = [...new Uint8Array(raw)].map(x => x.toString(16).padStart(2, "0")).join("");
  if (hash !== expectedHash) throw Error("快照与本版清单不符");
  const d = JSON.parse(new TextDecoder().decode(buffer));
  if (d.kind !== "research_draft" || d.released !== false || d.audit.grid !== d.units.length
      || d.audit.projects !== d.projects.length || d.audit.selected || d.audit.submissions
      || d.projects.some(p => p.selected !== false || p.released !== false || p.cost_yuan !== null)
      || d.routes.some(r => r.selected.length || r.cost_yuan !== null)) {
    throw Error("不是可识别的待审快照");
  }
  renderAnnualPlan(host, d);
}

export function attachPlanReader(container) {
  const details = document.createElement("details");
  details.innerHTML = '<summary>养护规划与年度建议</summary><p>从同一 H4 目录选择 snapshot.json 和 manifest.json，仅在本机读取。</p>'
    + '<input aria-label="选择快照与清单" type="file" accept=".json" multiple><div data-plan-output></div>';
  const host = details.querySelector("[data-plan-output]");
  details.querySelector("input").onchange = async event => {
    const files = [...event.target.files];
    const view = node("div", "", "正在核对本地方案…");
    host.replaceChildren(view);
    try {
      const manifest = JSON.parse(await files.find(f => f.name === "manifest.json").text());
      if (files.length !== 2 || manifest.released !== false || manifest.submissions !== 0) throw Error();
      await loadPlan(view, await files.find(f => f.name === "snapshot.json").arrayBuffer(), manifest.files["snapshot.json"]);
    } catch {
      view.textContent = "请核对是否选择了同一版本的快照和清单。";
    }
  };
  container.append(details);
}

function node(tag, cls, ...parts) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.append(...parts);
  return e;
}
const box = (...parts) => node("div", "ap-box", ...parts);
const row = (...parts) => node("div", "ap-row", ...parts);
const title = text => node("h2", "", text);
const note = text => node("p", "", text);
const badge = (text, cls = "") => node("span", "ap-tag " + cls, text);
const num = n => n == null ? "待核" : n.toLocaleString("zh-CN");
const km = n => (n / 1000).toFixed(3);
const stake = m => "K" + Math.floor(m / 1000) + "+" + String(m % 1000).padStart(3, "0");
const place = u => stake(u.start_m) + " – " + stake(u.end_m);
const dir = u => (u.direction === "UP" ? "上行" : "下行") + " · " + u.lane + " 车道";
const sum = (a, f) => a.reduce((v, item) => v + f(item), 0);
const labels = {full_5:"五项齐备", pci_fallback:"仅 PCI 趋势", quality_blocked:"隔离", other_pavement:"其他路面"};
const ref = {yes:"参考命中", no:"参考未命中", unknown:"参考缺项", endpoint_review:"端点待审", conflict:"口径冲突"};
const flag = {safety_recheck:"安全复查", preventive_review:"预防候选", rehab_review:"修复核查",
  repair_inspection:"维修复查", decline_review:"衰减核查", rule_review:"条文会审"};
function button(text, click, cls = "") {
  const b = node("button", cls, text);
  b.type = "button";
  b.onclick = click;
  return b;
}
function select(label, pairs, value, update) {
  const el = node("select");
  el.setAttribute("aria-label", label);
  for (const [id, name] of pairs) el.add(new Option(name, id));
  el.value = value;
  el.onchange = () => update(el.value);
  return el;
}
function table(headers, values) {
  const t = node("table");
  const header = t.createTHead().insertRow();
  headers.forEach(h => header.append(node("th", "", h)));
  const body = t.createTBody();
  for (const cells of values) {
    const line = body.insertRow();
    cells.forEach(v => line.insertCell().append(v ?? "待核"));
  }
  return node("div", "ap-scroll", t);
}
function exportCSV(id, label, headers, rows) {
  const quote = v => {
    const value = String(v ?? "");
    const safe = /^\s*[=+@-]/.test(value) ? "'" + value : value;
    return '"' + safe.replaceAll('"', '""') + '"';
  };
  const lines = [["版本", ...headers], ...rows.map(r => [id, ...r])];
  const url = URL.createObjectURL(new Blob(["\ufeff", lines.map(r => r.map(quote).join(",")).join("\r\n")],
    {type:"text/csv;charset=utf-8"}));
  const a = node("a");
  a.href = url;
  a.download = label + "-" + id + ".csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
function legend(pairs) {
  return node("div", "ap-legend", ...pairs.map(([color, name]) => {
    const dot = node("i");
    dot.style.background = color;
    return node("span", "", dot, name);
  }));
}

function renderAnnualPlan(host, d) {
  const byRoute = new Map(d.routes.map(r => [r.route_id, r]));
  const byProject = new Map(d.projects.map(p => [p.project_id, p]));
  const byUnit = new Map(d.units.map(u => [u.segment_id, u]));
  const names = k => byRoute.get(k).name;
  const year = d.years[0];
  const tabs = ["路网总览", "桩号与证据", "滚动项目库", "年度建议", "资源与送审"];
  let route = "", tab = 0, filter = "", lane = "", direction = "", selected = "", month = "", branch = "daily";
  let query = "", page = 0, rows, routes, projects, body, output, trials = [], outlook = "";
  function jump(index, id = route, type = "", sid = "") {
    tab = index;
    route = id;
    filter = type;
    selected = sid;
    page = sid ? Math.floor(d.units.filter(u => u.route_id===id).findIndex(u => u.segment_id===sid)/12) : 0;
    lane = direction = query = month = outlook = "";
    branch = "daily";
    draw();
    if (sid) body.querySelector("[data-unit-detail]")?.scrollIntoView({block:"start"});
  }
  function pager(list, headings, cells, csvHead, csvRows, label) {
    const count = Math.ceil(list.length / 12);
    page = Math.max(0, Math.min(page, count-1));
    const prev = button("上一页", () => { page--; draw(); });
    const next = button("下一页", () => { page++; draw(); });
    prev.disabled = page <= 0;
    next.disabled = page+1 >= count;
    output = () => exportCSV(d.plan_id, label, csvHead, list.map(csvRows));
    if (!list.length) return note("当前范围没有符合条件的记录。");
    return node("div", "ap-stack", table(headings, list.slice(page*12, page*12+12).map(cells)),
      row(note("共 " + num(list.length) + " 条 · " + (page+1) + " / " + count + " 页"), row(prev, next)));
  }
  function draw() {
    const scoped = r => !route || r.route_id === route;
    routes = d.routes.filter(scoped);
    rows = d.units.filter(scoped);
    projects = d.projects.filter(scoped);
    const selector = select("管养路段", [["", "全路网"], ...d.routes.map(r => [r.route_id,r.name])], route,
      v => jump(tab, v));
    const actions = row(selector, button(["导出路段对照","导出匹配单元","导出项目明细",
      branch === "daily" ? "导出日常表" : branch === "defer" ? "导出暂缓表" : "导出工程表","导出送审清单"][tab],
      () => output(), "ap-primary"));
    const head = row(node("div", "", row(node("h1", "", year + " 年养护规划与年度建议"), badge("待审草案","warm")),
      note("实测截止 " + d.fact_cutoff + "　·　情景日 " + d.decision_date + "　·　第 " + d.revision + " 版")), actions);
    const menu = node("nav", "ap-tab", ...tabs.map((t, i) => {
      const b = button(t, () => jump(i));
      b.setAttribute("aria-pressed", tab === i);
      return b;
    }));
    body = node("div", "ap-stack");
    [overview, evidence, library, annual, resources][tab]();
    const footer = node("p", "ap-foot", "本地研究草案 · " + d.plan_id + "　|　H3 " + d.h3_run + "　|　未签发，未外发");
    host.replaceChildren(node("div", "annual-plan ap-stack", head, menu, body, footer));
  }
  function overview() {
    const total = f => sum(routes, f);
    const count = k => total(r => r.actions[k] || 0);
    const kpi = (name, n, sub, action, color) => {
      const k = button("", action, "ap-kpi " + color);
      k.replaceChildren(node("span", "", name), node("strong", "", num(n)), note(sub));
      return k;
    };
    const active = projects.filter(p => p.status === "candidate");
    body.append(node("div", "ap-kpis",
      kpi("安全复查单元", count("safety_recheck"), "坑槽或抗滑线索 · 未定性", () => jump(1, route, "safety_recheck"), "amber"),
      kpi("在审预防候选", active.length, km(total(r => r.candidate_m))+" 车道公里 · 核验列入 0", () => jump(2), "teal"),
      kpi("日常日历窗口", total(r => r.calendar), num(total(r => r.repair_items))+" 条维修复查另列", () => jump(3), ""),
      kpi("主网格单元", rows.length, "运营 " + num(total(r => r.operational)) + " · 其余分流复核", () => jump(1), "")));
    const colors = ["#177e75", "#7da7cd", "#df974b", "#a5b2bf"];
    const bars = routes.map(r => {
      const bar = node("div", "ap-bar");
      Object.keys(labels).forEach((k,i) => {
        const part = node("span");
        part.style.width = (r.counts[k] || 0) * 100/r.grid + "%";
        part.style.background = colors[i];
        part.title = labels[k] + " " + num(r.counts[k] || 0);
        bar.append(part);
      });
      return [button(r.name, () => jump(1,r.route_id), "ap-link"), bar, num(r.grid),
        num(r.actions.safety_recheck || 0), num(r.project_ids.length)];
    });
    const queue = box(title("复核事项"), note("同一单元可有多项，数量不相加。"));
    for (const k of ["safety_recheck","repair_inspection","rehab_review","decline_review","rule_review"]) {
      const b = button("", () => jump(1, route, k), "ap-issue");
      b.append(flag[k], node("strong","",num(count(k))+"  ›"));
      queue.append(b);
    }
    queue.append(note("上年执行、外部评定和预算待补。四类资源均未核验。"));
    body.append(node("div","ap-grid",box(title("路段覆盖与候选分布"),
      legend(Object.values(labels).map((v,i) => [colors[i],v])),
      table(["路段","主网格构成","单元","安全复查","候选"],bars)), queue));
    const nh = ["路段","可对照 km","未纳入 km","MQI","PQI","MQI 优等率","PQI 优等率","中及以下"];
    const values = routes.map(r => {
      const a = r.rating, v = a.values, f = n => n == null ? "待补" : n.toFixed(2);
      return [r.name,km(a.valid_m),km(a.unavailable_m),f(v.mqi),f(v.pqi),f(v.mqi_excellent_pct),
        f(v.pqi_excellent_pct),num(v.below_good)];
    });
    const g = d.targets;
    const gaps = node("details","",node("summary","","查看五项参考差额"),
      table(["路段","MQI 分","PQI 分","MQI 优等率百分点","PQI 优等率百分点","中及以下单元数"],
        routes.map(r=>[r.name,...["mqi","pqi","mqi_excellent_pct","pqi_excellent_pct","below_good"]
          .map(k=>r.rating.gap[k]?.toFixed(2) ?? "待补")])),
      note("差额仅针对历史可用范围，0 表示该范围没有观察到缺口。年度评定和正式应评范围仍待补。"));
    body.append(box(title("方向级评定对照"),note("广东路段参考目标　MQI ≥ "+g.mqi+"　PQI ≥ "+g.pqi+
      "　优等路率分别 ≥ "+g.mqi_excellent_pct+"%、"+g.pqi_excellent_pct+"%　无中及以下单元"),
      table(nh, values),note("均值和优等率按可用方向里程计算，优等率单位为 %。未纳入里程按双向台账与可用长度之差列示。正式应评范围待核。"),gaps));
    output = () => exportCSV(d.plan_id,"路段覆盖与评定",[...nh,"主网格","运营","安全复查","候选ID","核验列入","核准金额元"],
      routes.map((r,i) => [...values[i],r.grid,r.operational,r.actions.safety_recheck || 0,r.project_ids.join("、"),r.selected.length,r.cost_yuan]));
  }

  function detail(u) {
    const p = byProject.get(u.project_id);
    const card = box(row(title(names(u.route_id) + "　" + place(u)), badge(dir(u))),
      note(labels[u.status] + " · " + (ref[u.reference] || "不作沥青需求判别")), node("strong", "", u.follow_up));
    card.dataset.unitDetail = u.segment_id;
    if (u.scores) {
      const keys = ["pci_standard","rqi","rdi","pbi","sri","pqi"];
      card.append(table(["PCI","RQI","RDI","PBI","SRI","PQI"],[keys.map(k => u.scores[k]?.toFixed(2) ?? "缺测")]));
      const trend = Object.entries(u.trend).map(([k,v]) => (k === "rqi" ? "RQI" : "PCI")+" "+v.toFixed(2)).join("　");
      if (trend) card.append(note("三期年均下降值　"+trend+" · 负数为上升，可比性待核"));
      for (const x of u.distress) card.append(note(x.name+" · 原检测 "+x.measured+" "+x.unit+" · "+x.locator));
    }
    if (p) {
      const atom = p.members.map(m => d.atoms[m]).find(a => a.segment_id === u.segment_id);
      card.append(node("h3","",p.project_id+" · "+(p.status === "candidate" ? "候选待核" : "退出草案")),
        note("5310 表 5.3.2-1 参考命中，地方阈值和补查未签认。"+p.holds.join("，")),
        table(["互斥备选","原检测面主体试算（元）","仍需核查"],atom.options.map(o =>
          [o.treatment,o.main_trial ? num(+o.main_trial.low_yuan)+" – "+num(+o.main_trial.high_yuan) : "待估",
            o.method_gaps.map(k => d.checks[k] || k).join("、") || "核设计与前置工序"])),
        note("原检测面 "+num(atom.measurement.area_m2)+" ㎡ · "+atom.measurement.area_locator+"。主体试算不可相加。"));
    }
    if (u.risk) card.append(note("无措施预测 · PCI 低于 90 的概率范围，按模型和交通情景取极值"),
      table(d.years.map(String), [d.years.map(y => u.risk[y] ? u.risk[y].map(v => (v*100).toFixed(1)+"%").join(" – ") : "待更新")]));
    card.append(note(u.segment_id+" · "+(u.locator || "缺原表位置")),
      note("上游复核单　"+[...u.h1,...u.h2,...(p?.h3 || [])].join(" · ")));
    return card;
  }
  function evidence() {
    const matches = u => !filter || (filter === "preventive_review"
      ? byProject.get(u.project_id)?.status === "candidate"
      : u.status === filter || u.actions.includes(filter) || u.reference === filter);
    let scope = rows.filter(matches);
    const options = [["","全部去向"], ...Object.entries(flag),["unknown","参考缺项"],...Object.entries(labels)];
    const update = fn => value => { fn(value); page = 0; selected = ""; draw(); };
    const lanes = [...new Set(rows.map(u => u.lane))].sort();
    const controls = row(select("复核事项",options,filter,update(v => filter=v)),
      select("方向",[["","双向"],["UP","上行"],["DOWN","下行"]],direction,update(v => direction=v)),
      select("车道",[["","全部车道"],...lanes.map(v => [v,v+" 车道"])],lane,update(v => lane=v)));
    const shade = probability => "hsl(206 55% "+(94-65*probability)+"%)";
    const risk = u => u.risk?.[outlook];
    const span = u => risk(u) ? risk(u).map(x=>(x*100).toFixed(1)+"%").join(" – ") : "无预测";
    controls.append(select("地图图层",[["","实测复核事项"],
      ...d.audit.forecast_years.map(y=>[String(y),y+" 年预测储备"])],outlook,v=>{outlook=v; draw();}));
    const eligible = u => (!direction || u.direction === direction) && (!lane || u.lane === lane);
    scope = scope.filter(eligible);
    const map = box(row(title("桩号带状图 · "+num(scope.length)+" 个匹配单元"), controls),
      outlook ? legend([[shade(0),"0%"],[shade(.5),"50%"],[shade(1),"100%"],["#6b7280","无预测"],["#e8eef1","未选"]]) :
      legend([["#d16b33","安全复查"],["#14786e","预防候选"],["#728dc3","修复核查"],["#6b7280","隔离 / 其他"],
        ["#99bcb9","其余匹配"],["#e8eef1","未选"]]));
    if (outlook) map.append(note("色深按该年 PCI 低于 90 的最高情景概率连续变化。表内显示情景范围，仅供安排调查。"));
    const chosen = scope.find(u => u.segment_id === selected) || scope.find(u => u.actions.includes("safety_recheck")) || scope[0];
    const pick = u => {
      selected = u.segment_id;
      page = Math.floor(scope.indexOf(u)/12);
      draw();
      body.querySelector("[data-unit-detail]").scrollIntoView({block:"start"});
    };
    for (const r of routes) {
      const lines = new Map();
      for (const u of rows.filter(x => x.route_id === r.route_id && eligible(x))) {
        if (!lines.has(dir(u))) lines.set(dir(u),[]);
        lines.get(dir(u)).push(u);
      }
      if (!lines.size) continue;
      const axis = row(button(r.name, () => jump(1,r.route_id,filter),"ap-link"),
        note(stake(r.start_m)+" – "+stake(r.end_m)));
      map.append(axis);
      for (const [name, units] of lines) {
        const canvas = node("canvas");
        canvas.width = 2600; canvas.height = 40;
        canvas.setAttribute("aria-label",r.name+" "+name+"，下方按单元列出明细");
        const ctx = canvas.getContext("2d");
        const x = m => (m-r.start_m)*canvas.width/(r.end_m-r.start_m);
        const color = u => !matches(u) ? "#e8eef1" : outlook ? (risk(u) ? shade(risk(u)[1]) : "#6b7280")
          : u.actions.includes("safety_recheck") ? "#d16b33"
          : u.project_id && byProject.get(u.project_id).status === "candidate" ? "#14786e"
          : u.actions.includes("rehab_review") ? "#728dc3" : !u.scores ? "#6b7280" : "#99bcb9";
        for (const u of units) {
          ctx.fillStyle = color(u);
          ctx.fillRect(Math.floor(x(u.start_m)),5,Math.max(1,Math.ceil(x(u.end_m))-Math.floor(x(u.start_m))),30);
        }
        if (chosen && units.includes(chosen)) {
          ctx.strokeStyle = "#102d43"; ctx.lineWidth = 4;
          ctx.strokeRect(x(chosen.start_m)-4,2,Math.max(10,x(chosen.end_m)-x(chosen.start_m)+8),36);
        }
        const at = e => {
          const rect = canvas.getBoundingClientRect();
          const m = r.start_m+(e.clientX-rect.left)/rect.width*(r.end_m-r.start_m);
          return units.find(u => u.start_m<=m && m<u.end_m);
        };
        canvas.onmousemove = e => { const u=at(e); canvas.title = u ? place(u)+"　"+(outlook ? span(u) : u.follow_up) : ""; };
        canvas.onclick = e => { const u=at(e); if (u && matches(u)) pick(u); };
        map.append(node("div","ap-stripe",node("span","",name),canvas));
      }
    }
    body.append(map);
    if (chosen) body.append(detail(chosen));
    const riskHead = outlook ? [outlook+" 年 PCI < 90 情景概率"] : [];
    body.append(box(title("匹配单元"), pager(scope,["路段","方向与车道","起终桩号","状态",...riskHead,"复核事项"],
      u => [names(u.route_id),dir(u),button(place(u),()=>pick(u),"ap-link"),labels[u.status],...(outlook?[span(u)]:[]),u.follow_up],
      ["单元ID","管养路段","方向","车道","起点米","终点米","去向","项目ID","原始位置",...riskHead],
      u => [u.segment_id,u.route_id,u.direction,u.lane,u.start_m,u.end_m,u.follow_up,u.project_id,u.locator,
        ...(outlook?[span(u)]:[])],"单元与去向")));
  }

  function projectTable() {
    const search = node("input");
    search.type="search";
    search.placeholder = "项目 ID、工法或桩号";
    search.setAttribute("aria-label","筛选项目");
    search.value=query;
    const open = p => jump(1, p.route_id, "", p.segments[0]);
    const results = node("div");
    body.append(box(row(title("预防养护工程 · 核验列入 0 项"), search),
      note("候选原区间与核准工程量分列。补查前不填施工窗口、工程量或估算。"), results));
    search.oninput = () => { query=search.value.trim(); page=0; refresh(); };
    function refresh() {
      const list = projects.filter(p => [p.project_id, place(p),...p.segments,...Object.values(p.methods)]
        .join(" ").toLowerCase().includes(query.toLowerCase()));
      results.replaceChildren(pager(list,["位置与证据","方向","原区间 m","备选数","提议年份","提议工法","年度状态","待核事项"],
        p => [button(names(p.route_id)+" "+place(p),()=>open(p),"ap-link"),dir(p),p.lane_m,
          Object.keys(p.methods).length,p.proposed_year || "待定",p.methods[p.proposed_method] || "待选",
          p.status === "candidate" ? "未列入" : "已退出", p.holds.join("，")],
        ["项目ID","需求ID","管养路段","方向","车道","起点米","终点米","原区间米","提议年","提议工法","结转来源年","草案状态","工程量km","工程估算元","核验列入","依据"],
        p => [p.project_id,p.need_ids.join("、"),p.route_id,p.direction,p.lane,p.start_m,p.end_m,p.lane_m,
          p.proposed_year,p.methods[p.proposed_method],p.carry_from,p.status,p.quantity_km,p.cost_yuan,"否",p.holds.join("，")],"预防年度建议"));
    }
    refresh();
  }
  function library() {
    const lines = d.rolling.filter(r => !route || r.route_id === route);
    const range = v => v ? v.map(n => n.toFixed(2)).join(" – ") : "待更新";
    const charts = d.years.map(y => {
      const selectedYear = lines.filter(s => s.year === y);
      const scenarios = d.forecasts.scenarios.filter(s => (!route || s.route_id === route) && s.target_year === y);
      const totals = {};
      for (const s of scenarios) {
        const key=s.model+"/"+s.scenario;
        totals[key] = (totals[key] || 0) + s.warning_lane_km;
      }
      const v = Object.values(totals);
      return {y, count:sum(selectedYear,s=>s.calendar), proposed:sum(selectedYear,s=>s.proposed.length),
        bounds:v.length ? [Math.min(...v),Math.max(...v)] : null};
    });
    const max = Math.max(1,...charts.map(c => c.bounds?.[1] || 0));
    const years = node("div","ap-years");
    for (const c of charts) {
      const bar = node("div","ap-bar");
      if (c.bounds) {
        const band = node("span");
        band.style.marginLeft = 100*c.bounds[0]/max+"%";
        band.style.width = 100*(c.bounds[1]-c.bounds[0])/max+"%";
        bar.append(band);
      }
      years.append(node("div","",title(String(c.y)),node("strong","",range(c.bounds)),bar,
        note(num(c.count)+" 个日历窗口"),note("调年提议 "+c.proposed+" · 资金待估")));
    }
    body.append(box(title("五年滚动规划 · PCI 预警期望车道公里"), years,
      note("按单元长度乘 PCI 低于 90 的预测概率，同一模型与交通情景先汇总，再取极值。情景跨度不表示置信区间。")),
      box(title("项目版本与变更"),note("第 "+d.revision+" 版 · "+(d.parent ? "上版 "+d.parent : "首次建库")+" · "+d.delta.request.reason),
        note("当前范围关联 "+projects.filter(p=>d.delta.after.includes(p.project_id)).length+
          " 个草案。工程实施、设计签认及交验记录独立核对，上年执行尚待补件。")));
    projectTable();
  }
  function annual() {
    const groups = [["daily","日常作业"],["preventive","预防工程"],["defer","暂缓与加强"]];
    body.append(box(row(title("年度建议"),row(...groups.map(([key,name]) => {
      const b=button(name,()=>{ branch=key; page=0; query=""; draw(); });
      b.setAttribute("aria-pressed",key===branch);
      return b;
    }))),note((year-1)+" 年计划批复、实际完成、取消与结转资料待补。补查后重核对策、量价和四类资源。")));
    if (branch === "preventive") return projectTable();
    if (branch === "defer") {
      const heads = ["管养路段","待核需求","确认暂缓","加强作业费用","处理方式"];
      const v = routes.map(r => [r.name,r.references.yes || 0,0,"待估","核实地方阈值、责任方、工作量和复查节点"]);
      body.append(box(title("达阈但未列入的项目"),note("尚无已签认达阈记录。不能从待核需求推定延期。"),table(heads,v)));
      output=()=>exportCSV(d.plan_id,"延期复核",heads,v);
      return;
    }
    const all = d.daily.filter(w => !route || w.route_id === route);
    const options = [["","全年含无时段线索"],["repair","维修复查线索"],...Array.from({length:12},(_,i)=>[String(i+1),(i+1)+" 月"]) ];
    const list = all.filter(w => !month || (month === "repair" ? w.segment_id :
      w.window_start && +w.window_start.slice(5,7) <= +month && +w.window_end.slice(5,7) >= +month));
    const counts = {};
    for (const w of list) {
      const k = w.segment_id ? "维修复查线索" : w.task;
      counts[k] = (counts[k] || 0)+1;
    }
    body.append(box(row(title("日常养护年度建议"),select("计划月份",options,month,v=>{ month=v; page=0; draw(); })),
      note("Ⅰ级研究假设，按自然周期和事件触发编制。月筛选含跨月窗口，月份之间不能相加。"),
      node("div","ap-legend",...Object.entries(counts).map(([k,v]) => badge(k+" "+num(v)))),
      pager(list,["管养路段","事项","起始","结束","范围或证据","状态"],
        w => [names(w.route_id),w.task,w.window_start,w.window_end,w.segment_id ?
          button(place(byUnit.get(w.segment_id)),()=>jump(1,w.route_id,"",w.segment_id),"ap-link") : w.scope,w.status],
        ["作业ID","路段","事项","起始","结束","范围","单元ID","核定数量","估算元","状态","依据"],
        w => [w.work_id,w.route_id,w.task,w.window_start,w.window_end,w.scope,w.segment_id,w.quantity,w.cost_yuan,w.status,w.basis],
        "日常年度建议")));
  }
  function resources() {
    const list=d.resources.filter(r=>!route || r.route_id===route);
    const requirements=[...new Map(list.map(a=>[a.kind,a])).values()];
    body.append(box(title("资源平衡 · "+routes.length+" 个路段"),note("检查、日常与工程费用均待核。缺口尚不能计量。"),
      table(["资源","本版状态","复核重点"],requirements.map(a=>[a.kind,badge(a.status,"warm"),a.request]))),
      trialPanel(), box(title("年度补查项目"),node("div","ap-legend",...Object.values(d.survey).map(v=>badge(v)))));
    const tasks = d.tasks.filter(t=>!route || t.route_id===route);
    body.append(box(title("按路段送审 · "+tasks.length+" 份材料"),
      note("经营管理单位编制，直属上级单位审核。按属地核实报送及抄送对象。当前没有自动外发。"),
      pager(tasks,["路段","材料","状态","建议复核人","补件要求"],
        t=>[names(t.route_id),t.title,["rating","execution"].includes(t.kind) ? "待补" : "草案待审",t.reviewer,t.request],
        ["任务ID","管养路段","责任单位待核","材料","建议复核人","补件要求","外发"],
        t=>[t.task_id,t.route_id,t.owner,t.title,t.reviewer,t.request,"否"],"送审核对清单")),
      box(title("实施反馈 · "+d.feedback.filter(f=>!route || f.routes.includes(route)).length+" 条待核回执"),
        ...Object.values(d.feedback_requirements).map(note)));
  }
  function trialPanel() {
    const file = node("input");
    file.type = "file";
    file.accept = ".json";
    file.multiple = true;
    file.setAttribute("aria-label","选择本版试排结果");
    const result = node("div","ap-stack");
    const states = {conditional_suggestion:"条件试排", initial_pending_survey:"初选待补查", return_for_review:"返回复核",
      deferred:"暂缓", pending:"待核", prior_closed:"上年已闭合假设"};
    const outcome = {resource_gap:"资源存在缺口，整套试排待重算", review_required:"部分项目待复核",
      conditional_only:"所选项目在假设下均可试排"};
    const reasons = {"funding:shortfall":"可用资金不足", "funding:missing":"可用资金待补",
      previous_execution_missing:"上年执行待核", threshold_unconfirmed:"达阈情况待核", ranking_pending:"排序待核",
      quantity_or_price_missing:"工程量或价格待补", tie_review:"同分待核", survey_incomplete:"补查未完成",
      unfunded_gap:"加强日常计费后超支", funding_unknown:"资金余额未知", routine_funding_missing:"日常资金待核",
      routine_funding_shortfall:"单列日常资金不足", enhanced_work_required:"加强作业未报",
      enhanced_price_missing:"加强作业单价待补", recheck_before_work_ends:"复查早于作业结束"};
    function describe(code) {
      if (code.startsWith("traffic:diversion:")) return "分流通道冲突 · "+code.split(":")[2];
      if (code.startsWith("construction:crew:")) return "共用班组冲突 · "+code.split(":")[2];
      if (code.startsWith("repeat_review:")) return "补查变化 · "+({price:"价格",quantity:"工程量",budget:"预算",
        cause:"病因",method:"工法",new_measurement:"实测数据"})[code.split(":")[1]];
      if (code.startsWith("upstream:")) return flag[code.split(":")[1]] || "结构分界待核";
      return reasons[code] || code;
    }
    const amount = value => value == null ? "待核" : num(Number(value));
    function show() {
      result.replaceChildren();
      for (const trial of trials) {
        const lines = Object.entries(trial.lines);
        if (!lines.every(([,l])=>!route || l.route_id === route)) {
          result.append(note("该试排包含当前筛选外的项目。切换到全路网查看完整资金池。"));
          continue;
        }
        const balances = Object.entries(trial.ledgers).map(([pool,a]) => [pool,amount(a.available_yuan),
          amount(a.engineering_yuan),amount(a.enhanced_yuan),amount(a.remaining_yuan),
          a.kind === "preventive" ? amount(a.separate_routine_remaining_yuan) : "同池核算"]);
        const funding = Object.entries(trial.ledgers).map(([pool,a]) => {
          const f=a.funding;
          return [pool,a.kind === "preventive" ? "预防专项净额" : "养护总额",amount(f.budget_yuan),
            ...["inspection_yuan","routine_yuan","reserved_yuan","committed_net_yuan"]
              .map(k=>a.kind === "preventive" ? "—" : amount(f[k]))];
        });
        const gaps = Object.values(trial.ledgers).flatMap(a=>a.gaps.filter(g=>!g.includes(":")).map(describe));
        result.append(row(node("h3","",trial.source),badge("假设试排 · 未核准","warm")),
          node("strong","",[outcome[trial.status], ...new Set(gaps)].join("，")),
          node("details","",node("summary","","查看额度及扣减依据"),note(trial.basis),
            table(["资金池","口径","起始元","检查元","日常元","预留元","未重列承诺元"],funding)),
          table(["资金池","可用元","工程元","加强日常元","本池余额元","另列日常余额元"],balances),
          table(["位置","状态","窗口（止日不含）","加强作业","复核原因"],lines.map(([pid,l]) => {
            const p=byProject.get(pid), w=l.selected_slot, extra=trial.enhanced.find(x=>x.project_id===pid);
            const reason = [...l.gaps,...(extra?.resource_issues || [])];
            const avoided = w ? [...new Set(l.attempts.flatMap(a=>a.issues))].map(g=>"已换期避开"+describe(g)) : [];
            return [button(names(p.route_id)+" "+place(p),()=>jump(1,p.route_id,"",p.segments[0]),"ap-link"),
              states[l.status]+(l.next_role === "A4" ? "" : " · "+l.next_role),w ? w.start+" 至 "+w.end : "未排",
              extra ? (extra.work ? extra.work.work+" "+extra.work.quantity+extra.work.unit : "待补") : "—",
              [...new Set(reason)].map(describe).concat(avoided).join("、") || "无已报冲突"];
          })),note("限本次选取的 "+lines.length+" 个候选。其他 "+trial.outside_subset+" 个草案未参加，真实预算未改变。"));
      }
    }
    file.onchange = async () => {
      try {
        const loaded = await Promise.all([...file.files].map(async f=>JSON.parse(await f.text())));
        for (const t of loaded) {
          if (t.plan_id !== d.plan_id || t.kind !== "hypothesis_only" || t.released !== false || t.year !== year ||
            !Object.hasOwn(outcome,t.status) || !Object.keys(t.lines).length ||
            !Object.entries(t.lines).every(([id,l])=>byProject.has(id) && byProject.get(id).route_id===l.route_id
              && l.released===false && Object.hasOwn(states,l.status))) throw Error();
        }
        trials = loaded;
        show();
      } catch {
        trials = [];
        result.replaceChildren(note("仅可载入本版 simulate 命令产生的试排结果。"));
      }
    };
    show();
    return box(title("资金与窗口试排对照"),note("选择一个或多个本版试排结果 JSON。假设单列，不写入项目库。"),
      row(file,button("清除试排",()=>{ trials=[]; file.value=""; show(); })),result);
  }
  draw();
}
