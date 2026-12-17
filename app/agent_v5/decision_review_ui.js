// Keep the mandate, the actual trials and the original project settings visually distinct.
import {decayModels} from "./countermeasures_ui.js";

export const reviewTool = "adapt_maintenance_program";
export const strategies = [["quality","优先达标"],["performance","路况改善优先"],["economy","节约资金"],
  ["low_carbon","低碳方案"],["net_benefit","净收益优先"],["service","交通服务优先"]];
const strategyName = k => strategies.find(([key])=>key===k)?.[1] || k;
const names = {baseline:"原试排", same_spend:"原支出封顶", exchange:"调整工法与年份", priority:"高速公路优先"};

export function decisionReviewUI(ui) {
  const { $, el, button, select, input, note, table, disclosure, number, drawer, extent,
    api, sessionURL, openTab, state, currentRoutes, routeName, methods, send, edit, inspect } = ui;
  const funds = n => n==null ? "—" : Math.abs(n)>=1e8 ? number(n/1e8,3)+" 亿元" : number(n/1e4,2)+" 万元";
  const gap = n => n==null ? "—" : number(n,3);
  const amount = n => (n>0?"+":"")+funds(n);
  const difference = n => (n>0?"+":"")+number(n,3);
  const choice = e => e.lastChild.value;

  function setup(options={}) {
    const s=state(), p=s.meta.parameters, policy=p.planning;
    const form=el("form","review-form");
    const horizon=select("review-horizon","规划期",[["5","五年规划"],["1","年度规划"]],options.library_years || options.horizon || 5);
    const scope=select("review-route","分析范围",[["","全项目"],...currentRoutes(s.meta).map(k=>[k,k+" · "+routeName(k)])],options.route_id || "");
    const goal=select("review-objective","主要目标",strategies,options.strategy || policy.strategy);
    const metric=select("review-metric","质量指标",[["PQI","PQI · 路面技术状况"],["MQI","MQI · 公路技术状况"]],options.metric || policy.metric);
    const model=select("review-model","衰减模型",[["","根据实测回看选择"],...decayModels],options.decay_model || "");
    const priority=select("review-priority","道路优先顺序",[["network","按各组目标统一安排"],["expressway","高速公路优先"]],options.priority || "network");
    const budget=input("review-total","本轮总额 / 万元",options.investment_yuan==null ? "" : options.investment_yuan/1e4,
      {min:.000001,placeholder:"沿用项目预算"});
    const hold=Object.assign(el("input"),{type:"checkbox",checked:Boolean(options.hold_spending)});
    const config=el("div","review-bounds");
    const update=()=>{
      const five=choice(horizon)==="5", year=s.meta.years.at(-1)+1;
      const custom=budget.lastChild.valueAsNumber;
      const money=Number.isFinite(custom)?custom*1e4:five?policy.total_yuan:p.budget_yuan;
      const caps=five?policy.annual_yuan.filter(n=>n!=null).length:0;
      priority.lastChild.disabled=choice(goal)!=="quality";
      if (priority.lastChild.disabled) priority.lastChild.value="network";
      const limits=[year+(five?"–"+(year+4):"")+" 年",money==null?"未设总额":funds(money),
        caps?"保留 "+caps+" 个年度上限":null,policy.enforce_targets?"逐年硬目标":null,
        policy.carbon_cap_t==null?null:"排放上限 "+number(policy.carbon_cap_t,3)+" 吨"].filter(Boolean);
      config.replaceChildren(el("strong","",limits.join(" · ")),
        note(!caps && money==null?"尚无资金限额。开始分析后可在对话中确认预算，也可先在项目库查看需求。":
          choice(priority)==="expressway"?"先保留全网达标里程改善量的 "+number(policy.retention_percent,2)+"%，再优先补足高速公路缺口。":
          "项目的规范下限、已录入规划和施工约束保持不变。","fine"));
    };
    horizon.lastChild.onchange=()=>{budget.lastChild.value="";update();};
    form.oninput=update;
    form.onchange=update;
    const start=Object.assign(el("button","primary","开始自主分析"),{type:"submit"});
    form.append(note("由 Agent 回看模型、核查目标缺口，尝试调整工法和年度。对照结果保留在本次会话。","review-intro"),
      el("div","grid review-fields",scope,horizon,metric,goal,priority,model),budget,
      el("label","check-line",hold,"调整后的总支出不超过同条件下的原试排"),
      config,note("工程计算在本机完成。在线模式仅发送脱敏的任务和汇总信息。项目库需在预览页手动保存。","fine"),
      el("div","review-actions",button("取消",()=>$("drawer").close()),start));
    form.onsubmit=event=>{
      event.preventDefault();
      if (s!==state()) return;
      const request={route_id:choice(scope)||null,library_years:+choice(horizon),metric:choice(metric),
        strategy:choice(goal),priority:choice(priority),decay_model:choice(model)||null,hold_spending:hold.checked,
        investment_yuan:choice(budget)==="" ? null : Math.round(budget.lastChild.valueAsNumber*1e6)/100};
      $("drawer").close();
      return send("自主决策 · "+(request.route_id || "全项目")+" · "+strategyName(request.strategy),request);
    };
    update();
    drawer("自主决策 · "+ui.projectName(s.meta),form);
  }

  function comparison(r) {
    const a=r.base,b=r.final;
    if (!b) return null;
    const rows=[["养护支出",funds(a.spend_yuan),funds(b.spend_yuan),amount(r.delta.spend_yuan)],
      ["路率缺口 · 公里·年",gap(a.shortfall_km_year),gap(b.shortfall_km_year),difference(r.delta.shortfall_km_year)],
      ["均值缺口 · 分·公里·年",gap(a.mean_gap_score_km_year),gap(b.mean_gap_score_km_year),difference(r.delta.mean_gap_score_km_year)],
      ["路况改善 · 分·公里·年",gap(a.score_km_year),gap(b.score_km_year),difference(r.delta.score_km_year)]];
    if (a.improvement_per_wan!=null && b.improvement_per_wan!=null) {
      rows.push(["每万元现值改善量¹",gap(a.improvement_per_wan),gap(b.improvement_per_wan),
        difference(b.improvement_per_wan-a.improvement_per_wan)]);
    }
    if (b.priority_closed_km_year!=null) rows.splice(2,0,["高速达标改善 · 公里·年",gap(a.priority_closed_km_year),
      gap(b.priority_closed_km_year),difference(r.delta.priority_closed_km_year)]);
    for (const [k,label,fn,delta] of [["net_benefit_yuan","净收益现值",funds,amount],["carbon_t","施工排放 · 吨",gap,difference],
      ["service","交通服务 · 分·车公里",gap,difference]]) {
      if (b[k]!=null && a[k]!=null && b.funded_units) rows.push([label,fn(a[k]),fn(b[k]),delta(r.delta[k])]);
    }
    const comparison=table(["同模型、同约束","原试排","本轮建议","变化"],rows);
    comparison.classList.add("review-compare");
    return comparison;
  }

  function previous(pair) {
    const rows=[["同年双方案单元","paired",number],["待核单元","pending",number],["拟安排单元","funded",number],
      ["支出","spend_yuan",funds],["路率缺口 · 公里·年","gap_km_year",gap],["均值缺口 · 分·公里·年","mean_gap",gap]];
    const result=disclosure("与第 "+pair.turn+" 轮建议对照"+(pair.parameters_changed?" · 项目参数已更新":""),
      note("范围、规划期、指标和模型相同。两次设置可能有多项变化，不能把全部差额归因于单个参数。","fine"),
      table(["指标","上次建议","本次建议"],rows.map(([label,k,format])=>[label,...[pair.prior,pair.current].map(
        x=>x[k]==null?"—":format(x[k]))])));
    result.open=pair.parameters_changed;
    return result;
  }

  function annualComparison(d) {
    const r=d.decision_review, miles=[], spending=[];
    let changed=false;
    d.years.forEach((y,i)=>{
      const groups=d.targets.filter(x=>x.year===y.year && x.evaluated_m>0);
      const km=key=>groups.reduce((sum,x)=>sum+x[key],0)/1000;
      const a=km("original_passed_m"),b=km("passed_m");
      changed ||= groups.some(x=>Math.abs(x.passed_m-x.original_passed_m)>1e-5);
      miles.push(groups.length?[String(y.year),gap(a),gap(b),difference(b-a)]:[String(y.year),"—","—","—"]);
      const original=Math.round(r.base.annual_spend_yuan[i]*100),advised=Math.round(y.spend_yuan*100);
      spending.push([String(y.year),number(original/1e6,2),number(advised/1e6,2),
        (advised>original?"+":"")+number((advised-original)/1e6,2)]);
    });
    function grid(rows) {
      const view=table(["年份","原试排","本轮建议","变化"],rows);
      view.classList.add("review-compare");
      return view;
    }
    const caption=!d.targets.some(x=>x.evaluated_m)?"缺少有效评定长度。":
      changed?"超出某组目标的里程不能抵扣其他分组或年度的缺口。":"所有有效分组逐年核对，达标里程均未变化。";
    return disclosure("逐年里程与支出对照",
      el("h4","",d.static_comparison?"静态达标里程 · 公里":"预测达标里程 · 公里"),
      note("按各道路分组的分界值计算，只统计有效评定长度。"+caption,"fine"),grid(miles),
      el("h4","","当年养护支出 · 万元"),grid(spending));
  }

  function recoveryComparison(r,stale) {
    const p=r.recovery_test, trial=p.reselection;
    const rate=x=>number(100*x,2)+"%";
    const contrast=table(["PCI 恢复比例","原试排","本轮建议","改善量之差"],[
      ["当前 "+rate(p.configured),gap(r.base.score_km_year),gap(r.final.score_km_year),difference(r.delta.score_km_year)],
      ["下限 "+rate(p.lower),gap(p.fixed_original.score_km_year),gap(p.fixed_proposed.score_km_year),difference(p.fixed_gain)]]);
    contrast.classList.add("review-compare");
    const box=disclosure(p.name+" · 恢复效果敏感性",
      note("本轮净增加 "+number(p.extra)+" 个采用该工法的单元。按已有区间下限检验 PCI 恢复比例，其余参数不变。"),
      el("h4","","固定两套计划，比较路况改善量 · 分·公里·年"),contrast,
      note("原试排和建议分别保持原有工法、施工年与支出。改善量均相对无新增养护情景计算。","fine"),
      el("h4","","按下限重新选工法和施工年"));
    if (trial) {
      box.append(note(p.name+" 从本轮建议的 "+number(p.proposed_count)+" 个单元变为 "+number(trial.count)+
        " 个。重新比选后全方案支出 "+funds(trial.spend_yuan)+"，路率缺口 "+gap(trial.shortfall_km_year)+" 公里·年。"));
    } else box.append(note(p.issue,"diagnostic"));
    box.append(note("区间依据为 "+p.source+"。该下限仅供检验，未替换本轮建议或项目参数。","fine"));
    if (!stale) box.append(button("核对该工法的效果参数",()=>edit(3,p.treatment_id),"link","arrow"));
    return box;
  }

  function methodLink(o,stale) {
    if (stale) return o.name;
    return button(o.name,async()=>{
      const s=state(),book=await methods.book(s);
      if (s===state()) drawer(o.name+" · 适用性与参数依据",methods.evidence(book.methods[o.id]));
    },"link");
  }

  function changedUnit(d,entry,stale) {
    const u=entry.sample;
    const options=[["原试排",u.original],["本轮建议",u.proposed]].filter(([,o])=>o);
    const data={origin:d.origin,metric:d.metric,years:d.years.map(r=>r.year),
      current_pci:u.origin_pci,current_score:u.start_score,pci_path:u.pci_path,score_path:u.baseline_path};
    const metric=select("change-curve","查看指标",[["score",d.metric],["pci","PCI"]],"score",draw);
    const chart=el("div");
    function draw() {
      chart.replaceChildren(methods.curves(data,options.map(([name,o])=>({...o,name:name+" · "+o.year+" 年"})),choice(metric)));
    }
    draw();
    const compare=table(["方案","实施年","工法","该单元估价"],options.map(([name,o])=>[
      name,o.year,methodLink(o,stale),funds(o.estimate_yuan)]));
    const basis={hi:"上限价",mid:"中位价",lo:"下限价"};
    const sources=u.area_m2!=null && disclosure("核对单价、年限和恢复比例",
      note("计价面积 "+number(u.area_m2,3)+" ㎡，按"+u.area_source+"计算。以下取值来自本轮试算。","fine"),
      ...options.map(([name,o])=>el("div","method-info",el("strong","",name+" · "+o.name),
        table(["取值项","采用值与依据"],[
          ["工法"+basis[o.cost_basis],number(o.unit_price,2)+" 元/㎡　"+o.unit_price_source+(o.price_proxy?" · "+o.price_proxy:"")],
          ["附属与预处理","附属 "+number(o.ancillary,2)+" 元/㎡，预处理 "+number(o.preparation,2)+" 元/㎡"],
          ["进场费",number(o.setup_yuan,2)+" 元/连续施工段"],
          ["采用年限",number(o.life_years)+" 年　"+o.life_source],
          ["PCI 恢复比例",number(100*o.recovery_pci,2)+"%　"+o.recovery_source]]))),
      note("恢复比例作用于实施年 PCI 距满分的差值，按采用年限逐年衰减。","fine"));
    drawer(u.route_id+" "+extent(u)+" · 调整前后",
      el("div","method-info",note([u.direction_code,u.lane_code,d.model_name].filter(Boolean).join(" · "),"fine"),
        compare,note("估价不含进场费。施工段拆分或合并时会重新计算进场费，方案总支出见本轮对照。","fine"),
        sources,metric,chart,note(u.source_locator,"fine"),
        button("查看原始评定单元",()=>inspect(u.segment_id),"link","arrow")));
  }

  function steps(d,stale) {
    const r=d.decision_review;
    const items = r.steps.map((x,i)=>el("li","",
      el("div","review-step",el("strong","",names[x.action]),el("span",x.accepted?"adopted":"",i===0?"对照":x.accepted?"采纳":"保留上轮")),
      el("p","",x.reason),note([x.tested!=null?"核查 "+number(x.tested)+" 种调整":null,
        x.moves!=null?"调整 "+number(x.moves)+" 处":null,x.reserve_units?"补入储备 "+number(x.reserve_units)+" 个单元":null,
        "支出 "+funds(x.spend_yuan),
        "路率缺口 "+gap(x.shortfall_km_year)+" 公里·年","均值缺口 "+gap(x.mean_gap_score_km_year)+" 分·公里·年"].filter(Boolean).join(" · "),"fine")));
    const test=r.funding_test;
    if (test) items.push(el("li","",el("div","review-step",el("strong","","资金限制检验"),el("span","","仅诊断")),
      el("p","",test.status==="tested"?test.identified?
        "仅解除资金限制后找到了缺口更小的组合。超出原限额的部分不会纳入建议。":
        "解除资金限制后，未发现必须超出原限额才能取得的改善。":test.note),
      test.status==="tested" && note(["对照支出 "+funds(test.spend_yuan),"路率缺口 "+gap(test.shortfall_km_year)+" 公里·年",
        "均值缺口 "+gap(test.mean_gap_score_km_year)+" 分·公里·年",test.exceeded_hold?"超出原试排金额":null,test.exceeded_total?"超出总额":null,test.exceeded_years.length?"超出年度上限 "+test.exceeded_years.join("、")+" 年":null].filter(Boolean).join(" · "),"fine")));
    const changes=r.changes;
    const action=(year,name)=>name?year+" 年 · "+name:"未安排";
    const examples=changes?.total ? el("div","review-edits",
      el("h4","","实际变更 · "+number(changes.total)+" 个单元"),
      note("调整工法或年份 "+number(changes.revised)+" 个，新增 "+number(changes.added)+" 个，转入储备 "+number(changes.removed)+
        " 个。点击样例路段可对照调整前后的性能曲线，完整记录见项目库 CSV。","fine"),
      table(["原试排","本轮建议","单元数","样例路段"],changes.examples.map(x=>[
        action(x.original_year,x.before),action(x.year,x.after),number(x.units),
        button(x.sample.route_id+" "+extent(x.sample),()=>changedUnit(d,x,stale),"link")]))) : null;
    return disclosure("查看每轮调整和停止原因",el("ol","review-steps",items),note(r.stop,"fine"),examples);
  }

  function forecasts(d) {
    if (!d) return note("历年资料不足以独立回看，本轮采用指定模型或项目默认模型。","fine");
    return disclosure("为什么选用"+d.model_name,el("p","",d.reason),...d.windows.slice().reverse().map(w=>
      el("div","review-window",el("b","",w.origin+" → "+w.target_year+" 年"),
        w.comparison.length ? table(["模型","共同实测","平均绝对误差","均方根误差","平均偏差"],
          w.comparison.map(x=>[x.model===d.selected?el("strong","",x.name):x.name,number(x.count),gap(x.mae),gap(x.rmse),gap(x.bias)])) :
          note(w.reason || "没有可回看的匹配记录。","fine"))),note("误差单位为 PCI 分。"+d.note,"fine"));
  }

  function limits(d) {
    const bound=d.decision_review.envelope;
    const rows=bound.groups.slice().sort((a,b)=>b.unavoidable_km-a.unavoidable_km);
    const lines=rows.map(r=>{
      const goal=d.targets.find(a=>a.year===r.year && a.group===r.group);
      const missing=goal?.gap_pp==null?null:goal.evaluated_m*goal.gap_pp/1e5;
      return [r.group,r.year,gap(r.baseline_gap_km),gap(r.potential_km),gap(r.unavoidable_km),
        d.selected_available?gap(missing):"—",number(goal.coverage_percent,1)+"%"];
    });
    return disclosure("逐年缺口与工法覆盖上限",note(bound.note,"fine"),
      (bound.unassessed||bound.partial)?note("缺目标或无有效里程 "+bound.unassessed+" 组次，覆盖不全 "+bound.partial+" 组次。","diagnostic"):null,
      rows.length?table(["道路分组","年份","基线缺口 / km","最多新增达标 / km","至少仍缺 / km","建议缺口 / km","覆盖率"],lines):null);
  }

  function evidence(d,traces,stale) {
    const r=d.decision_review,box=el("div","review-evidence");
    const link=sample=>button((sample.route_id||"")+" "+extent(sample),()=>inspect(sample.segment_id),"link");
    if (r.requests.length) {
      box.append(table(["待核事项","涉及单元","涉及缺口上界 / 公里·年","集中路线及单元数","原表样例"],r.requests.map(q=>[
        q.name,number(q.units),gap(q.at_stake_km_year),q.leading_route+" · "+number(q.route_units),link(q.sample)])),
        note("从需求触发年起，按道路分组和年度统计这些单元中未达标的里程，每组每年最多计入当期剩余缺口。上界只表示调查范围，不能当作养护收益。不同事项有重叠，不能相加。","fine"));
      for (const q of r.requests.filter(x=>x.kind==="parameters")) {
        box.append(el("div","review-step",el("span","",q.name+"需补齐"+q.fields.join("、")+"。"),
          !stale && button("核对并补录",()=>edit(3,q.treatment_id),"link","filter")));
      }
    }
    for (const trace of traces) {
      const title=trace.treatment_id?"参数核对":"现场调查";
      box.append(el("h4","",title+"样例 · "+trace.year+" 年 · "+trace.category),
        trace.trigger && el("p","",trace.trigger),note(trace.source_locator,"fine"),
        trace.recorded_distress.length>0 && note(trace.recorded_distress.map(x=>x.name+" "+number(x.quantity,3)+" "+x.unit).join(" · "),"fine"));
      if (trace.possible_causes?.length) box.append(disclosure("可能原因与调查项目 · "+trace.possible_causes.length+" 条线索",
        note("下列病因来自典型病害的规范关联，须结合调查结果确认。","fine"),
        ...trace.possible_causes.map(x=>el("div","rule-path",el("b","",x.symptoms.join("、")+" · "+x.layer),
          el("p","","可能原因　"+x.hypotheses),el("p","","核查内容　"+x.investigate),note(x.source+" · "+x.locator,"fine")))));
      if (trace.methods.length) box.append(table(["候选工法","本年状态","审核依据或待补条件"],trace.methods.map(m=>[
        methodLink(m,stale),m.state,m.pending.length?m.pending.join("、"):[...new Set(m.rules.map(x=>x.standard+" "+x.clause))].join("、")||"—"])));
      if (trace.survey_options?.length) box.append(disclosure("按调查结果查备选技术 · JTG/T 5310—2026 附录 B",
        ...trace.survey_options.map(x=>el("div","rule-path",el("b","",x.id+" · "+x.distress),
          el("p","",x.condition),el("ol","",x.methods.map(m=>el("li","",m))),note(x.locator,"fine")))));
      if (trace.pending.length) box.append(note("待核条件包括"+trace.pending.join("、")+"。","fine"));
      box.append(note(trace.note,"fine"));
    }
    return disclosure("待核清单与原表依据",box);
  }

  async function open(t,d,btn) {
    const s=state();
    btn.disabled=true;
    const title=btn.textContent;
    btn.textContent="正在核对建议和明细…";
    try {
      const page=await api(sessionURL("/reviews/"+t.turn_idx+"/preview"),{});
      if (s!==state()) return;
      s.libraryPage=page;
      s.libraryChoice={horizon:d.horizon,metric:d.metric,route_id:d.route_id,strategy:d.strategy,
        decay_model:d.decay_model,investment_yuan:d.investment_yuan};
      s.libraryFilters={};
      s.previewFromChat=false;
      await openTab("library");
    } finally {btn.textContent=title;btn.disabled=false;}
  }

  function render(t,d) {
    const s=state(), r=d.decision_review, stale=d.parameter_version!==s.meta.parameter_version;
    const audit=t.receipts.find(x=>x.tool_name==="review_forecast_models")?.result;
    const traces=t.receipts.filter(x=>x.tool_name==="investigate_treatment_gap").map(x=>x.result);
    const summary=el("section","review-summary",el("div","review-scope",[d.route_id || "全项目",
      d.origin+1+(d.horizon===5?"–"+(d.origin+5):"")+" 年",d.metric,strategyName(d.strategy),
      r.priority==="expressway"?"高速优先":null,r.hold_spending?"原支出封顶":null,d.model_name].filter(Boolean).join(" · ")),
      el("h3","",r.diagnosis.summary));
    summary.dataset.decision=t.turn_idx;
    const actionsTaken=[audit?.windows.length?"回看 "+audit.windows.length+" 期实测":null,
      r.changes?.total?"调整 "+number(r.changes.total)+" 个单元":r.final?"保留原试排":"核对需求",
      traces.length?"回查 "+traces.length+" 个原表样例":null].filter(Boolean);
    summary.append(note(actionsTaken.join("　·　"),"review-activity"));
    if (stale) summary.append(note("项目参数已改变。本轮作为历史记录保留，须重新分析才能查看新建议。","diagnostic"));
    if (r.final) {
      summary.append(el("p","","可用上限 "+funds(r.budget_yuan)+"，拟安排 "+number(r.final.funded_units)+" 个单元、"+
        number(r.final.sections)+" 个连续施工段，未用额度 "+funds(r.remaining_yuan)+"。"));
      if (r.accepted && r.delta.spend_yuan>0 && Math.abs(r.delta.shortfall_km_year)<1e-7) {
        const priority=r.delta.priority_closed_km_year>0?"高速公路路率缺口缩小。":
          r.final.improvement_per_wan!=null && r.final.improvement_per_wan<r.base.improvement_per_wan?"每万元改善量下降。若只看路率缺口，可按原支出复算。":
          "请结合均值和路况改善量判断是否值得。";
        summary.append(note("多花 "+funds(r.delta.spend_yuan)+"，"+(d.route_id?"该路线":"全网")+"路率缺口不变。"+priority,"review-tradeoff"));
      }
      summary.append(comparison(r));
      if (r.base.improvement_per_wan!=null && r.final.improvement_per_wan!=null)
        summary.append(note("¹ 路况改善量除以折现后的养护支出，单位为分·公里·年 / 万元。","fine"));
      const probe=r.recovery_test;
      if (probe?.reselection && probe.reselection.count!==probe.proposed_count)
        summary.append(note("若按 PCI 恢复区间下限重新比选，"+probe.name+" 将从 "+number(probe.proposed_count)+
          " 个单元变为 "+number(probe.reselection.count)+" 个。建议核对当地养护前后检测资料。","review-tradeoff"));
      if (r.envelope.min_gap_km_year>1e-7) summary.append(note(
        "在当前模型和可用工法下，路率缺口下界为 "+gap(r.envelope.min_gap_km_year)+" 公里·年。缺口按道路分组和年度累加。","fine"));
    } else {
      summary.append(el("p","","保留 "+number(d.demand_count)+" 条需求，"+number(d.comparison.paired_units)+" 个单元具有同年双方案。尚未得到可用的资金安排。"),
        note(r.diagnosis.action,"diagnostic"));
    }
    if (d.previous_review) summary.append(previous(d.previous_review));
    if (d.static_comparison) summary.append(note("缺少预测配对，年度方案按起报实测静态比较。","diagnostic"));
    const first=r.requests[0];
    if (r.final && ["funding","mixed","partial_coverage","tradeoff","spending_ceiling"].includes(r.diagnosis.code))
      summary.append(note(r.diagnosis.action,"diagnostic"));
    const hasPriority=first?.kind==="parameters" && ["coverage","mixed","no_eligible_sections"].includes(r.diagnosis.code);
    if (first) summary.append(el("div","review-next",el("strong","",hasPriority?"优先补录":first.kind==="parameters"?"待补参数":"优先复核"),
      el("span","",first.name+" · "+number(first.units)+" 个单元"+(first.route_count>1?"，"+first.leading_route+" 涉及 "+number(first.route_units)+" 个。":"。")),
      !stale && first.kind==="parameters" && button("查看缺项",()=>edit(3,first.treatment_id),"link","arrow")));
    const survey=r.requests.find(q=>q.kind==="survey" && q.at_stake_km_year>0);
    if (survey) summary.append(note((survey===first?"本项":survey.name+"涉及 "+number(survey.units)+" 个单元，")+
      "对应的路率缺口最多为 "+gap(survey.at_stake_km_year)+" 公里·年。该数值用于安排调查，不能当作预计改善量。","fine"));
    const actions=el("div","review-actions");
    if (!stale) {
      const primary=button(r.final?"查看建议项目库":"查看需求明细",()=>open(t,d,primary),"primary","stack");
      actions.append(primary);
    }
    actions.append(button(stale?"按新参数重新分析":"调整目标再分析",()=>setup(t.review_goal),"","filter"));
    if (!stale && !r.hold_spending && r.delta.spend_yuan>0) actions.append(button("按原支出复算",()=>
      send("按原支出封顶重新分析",{...t.review_goal,hold_spending:true}),"link"));
    if (!stale && !r.final) actions.append(button("核对项目参数",()=>edit(d.issue==="strategy_unavailable"?4:0),"link"));
    summary.append(actions);
    if (r.recovery_test) summary.append(recoveryComparison(r,stale));
    if (r.final && r.base.passed_km_year!=null) summary.append(annualComparison(d));
    if (r.steps.length) summary.append(steps(d,stale));
    if (!r.final && d.alternatives.length) {
      const eligible=d.alternatives.filter(x=>x.available);
      if (eligible.length) summary.append(disclosure("按相同约束可试算的其他目标 · 未代选",
        table(["目标","施工段","支出","路率缺口 / 公里·年"],eligible.map(x=>[x.name,number(x.sections),funds(x.spend_yuan),gap(x.shortfall_km_year)]))));
    }
    if (first || traces.length) summary.append(evidence(d,traces,stale));
    summary.append(limits(d),forecasts(audit));
    if (d.limitations.length) summary.append(disclosure("数据与估算范围",...d.limitations.map(text=>note(text,"fine"))));
    summary.append(note((d.algorithm==="network_search"?"网级搜索给出已找到的可行组合，未证明全局最优。":"")+
      "金额按参考价及项目输入估算，改善量为模型情景。本轮未自动保存。","fine"));
    return summary;
  }
  return {setup,render};
}
