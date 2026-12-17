// Only public actions and local receipt summaries enter the rail. No model reasoning is requested.
export const planningTools = {
  read_project_parameters:"读取项目参数", audit_data_readiness:"检查数据条件",
  profile_network_condition:"统计路网现状", benchmark_decay_models:"回看衰减模型",
  project_no_maintenance_baseline:"无新增养护情景", query_normative_evidence:"核对规范依据",
  plan_investigation_voi:"比选补测组合", generate_baseline_program:"试排基准方案",
  optimize_program_exchange:"局部交换", solve_constrained_variant:"求解约束方案",
  compare_candidate_plans:"比较候选方案", compute_gap_lower_bound:"估算缺口下界",
  run_sensitivity_probe:"检验工法敏感性", trace_unit_samples:"追溯单元样例"
};
const statuses={running:"执行中", completed:"已完成", paused:"待确认", failed:"未完成"};
const actions={load_skill:"载入技能",call_tools:"执行工具",request_human_checkpoint:"人工确认",submit_recommendation:"提交建议"};
const numeric=field=>field.value===""?null:field.valueAsNumber;
const references=reason=>[...new Set(reason.claims.map(claim=>claim.receipt_id))];
const objectives={
  low_carbon:["carbon_t","施工碳排放"], net_benefit:["net_benefit_yuan","净收益现值"], service:["service","交通服务改善量"]
};

export function syncMission(s,committed) {
  // An error may mean a committed partial run or a rollback. The session snapshot decides.
  if ("hitl" in committed) s.hitl=committed.hitl;
  if ("candidates" in committed) s.candidates=committed.candidates;
  const draft=s.libraryPage?.summary;
  if (!draft?.candidate_id || draft.id?.startsWith("lib_") || !s.candidates) return;
  if (!s.candidates.some(c=>c.candidate_id===draft.candidate_id &&
      c.selection_digest===draft.selection_digest && c.parameter_version===draft.parameter_version)) {
    s.libraryPage=s.libraryChoice=null;
    s.libraryFilters={};
    s.previewFromChat=false;
  }
}

export function thinkingPanelUI(ui) {
  const {$,el,button,tag,note,input,icon,table,disclosure,details,reference,tools,number,wan,
    state,edit,api,sessionURL,openTab,send,toast}=ui;
  const pane=$("thinking-pane"), toggle=$("thinking-toggle"), body=$("thinking-body"), list=$("thinking-steps");
  const narrow=matchMedia("(max-width:1080px)");
  const background=[document.querySelector(".mast"), $("sidebar"), document.querySelector(".views"), $("dialogue"), $("science")];
  let lastKey, lastOutput;
  function layout() {
    const overlay=!pane.hidden && narrow.matches;
    $("thinking-scrim").hidden=!overlay;
    for (const node of background) node.inert=overlay;
    if (overlay) {
      pane.setAttribute("role","dialog");
      pane.setAttribute("aria-modal","true");
      if (!pane.contains(document.activeElement)) $("thinking-close").focus();
    } else {
      pane.removeAttribute("role");
      pane.removeAttribute("aria-modal");
    }
  }
  function show(open) {
    pane.hidden=!open;
    toggle.setAttribute("aria-expanded",String(open));
    layout();
    if (!open) toggle.focus();
  }
  toggle.addEventListener("click",()=>show(pane.hidden));
  for (const id of ["thinking-close","thinking-scrim"]) $(id).addEventListener("click",()=>show(false));
  narrow.addEventListener("change",layout);
  document.addEventListener("keydown",event=>{
    if (pane.hidden || document.querySelector("dialog[open]")) return;
    if (event.key==="Escape" && (narrow.matches || pane.contains(event.target) || event.target===toggle)) show(false);
    if (!narrow.matches || event.key!=="Tab") return;
    const focusable=[...pane.querySelectorAll("button:not(:disabled), [tabindex='0'], summary")].filter(n=>n.getClientRects().length);
    const edge=event.shiftKey?focusable[0]:focusable.at(-1);
    if (event.target===edge) {
      event.preventDefault();
      (event.shiftKey?focusable.at(-1):focusable[0]).focus();
    }
  });

  function renderStep(s,turn) {
    const marker=el("span","step-marker",s.status==="completed"?icon("check"):s.status==="paused"?"Ⅱ":s.status==="failed"?"!":"");
    marker.setAttribute("aria-hidden","true");
    const item=el("li","thinking-step "+s.status,marker,
      el("div","step-kicker",el("b","",String(s.step).padStart(2,"0")+" · "+actions[s.action]),
        el("span","",statuses[s.status]),s.hitl && tag(s.hitl,"warn")),
      el("p","",s.thought_summary));
    if (s.skill_name) item.append(tag(s.skill_name,"skill"));
    s.tool_calls.forEach((call,index)=>{
      const id=s.receipt_ids[index], receipt=turn?.receipts.find(r=>r.receipt_id===id);
      const detail=disclosure((tools[call.tool] || call.tool)+(id?"  ["+id+"]":id===null?" · 未返回有效回执":""),
        el("code","",call.tool),details("调用输入",call.params),
        id && el("div","step-receipt",receipt?reference(turn,id):tag(id),s.receipt_summaries[index]),
        receipt && details("返回数据",receipt.result));
      detail.dataset.key=s.step+"-"+index;
      item.append(detail);
    });
    return item;
  }
  function trace({steps=[],hitl=null,candidates=[],stage=""}={}, turn=null) {
    const key=state().sid+":"+(turn?.turn_idx ?? "live");
    const output=JSON.stringify([key,steps,hitl?.checkpoint_id,candidates.length,stage]);
    if (lastOutput===output) return;
    const same=lastKey===key;
    const follow=body.scrollTop+body.clientHeight>=body.scrollHeight-40;
    lastKey=key;lastOutput=output;
    $("thinking-count").textContent=steps.length?steps.length+" 步":"";
    const status=steps.length?[turn?"第 "+turn.turn_idx+" 轮":"本轮进行中",
      candidates.length?candidates.length+" 个候选":null,hitl?.hitl_id].filter(Boolean).join(" · "):
      stage || (turn?"本轮未调用工程工具。":"对话开始后，可在这里查看工具输入、执行进度和依据。");
    $("thinking-status").textContent=status;
    const expanded=same?[...list.querySelectorAll("[data-key][open]")].map(n=>n.dataset.key):[];
    list.replaceChildren(...steps.map(step=>renderStep(step,turn)));
    for (const d of list.querySelectorAll("[data-key]")) if (expanded.includes(d.dataset.key)) d.open=true;
    if (!same) body.scrollTop=0;
    else if (follow && !expanded.length) body.scrollTop=body.scrollHeight;
  }
  function display(turn) {
    const s=state(), waiting=s.hitl?.kind==="confirm_parameters";
    $("parameter-button").classList.toggle("needs-confirmation",waiting);
    $("parameter-button").title=waiting?"规划已暂停，等待确认预算、目标和宽度":"";
    toggle.classList.toggle("pending",!!s.hitl);
    const current=turn?.route_kind==="agentic_v5_3" && turn===s.turns.at(-1);
    trace({steps:turn?.thinking_trace,hitl:current?s.hitl:turn?.hitl_checkpoint,
           candidates:current?s.candidates:turn?.candidate_summaries},turn);
  }
  function inspect(turn) {
    display(turn);
    show(true);
    if (!narrow.matches) body.focus();
  }

  function checkpoint(turn,cp,active) {
    const s=state(), goal=turn.review_goal;
    const confirm=cp.kind==="confirm_parameters", saved=s.meta.parameter_version!==cp.parameter_version;
    const card=el("section","mission-card hitl-card",
      el("div","mission-heading",tag(cp.hitl_id,"warn"),el("h3","",confirm?"确认项目参数":"选择下一步")),
      note([goal?.route_id || "全项目",goal?.library_years===1?"年度":"五年",goal?.metric].filter(Boolean).join(" · "),"mission-scope"));
    if (!active) {
      card.append(note("此确认已结束，原始设置可在本轮回执中查看。","fine"));
      return card;
    }
    const resume=(choice,extra={})=>send("继续当前规划",null,{choice,checkpoint_id:cp.checkpoint_id,...extra});
    if (!confirm) {
      const row=el("div","mission-actions",button("按现有条件继续",()=>resume("continue"),"primary"));
      if (cp.choices.includes("hold_spending")) row.append(button("以原支出封顶",()=>resume("hold_spending")));
      if (cp.choices.includes("solve_constrained_variant") && goal?.strategy==="quality")
        row.append(button("优先保障高速公路",()=>resume("solve_constrained_variant",{priority:"expressway"})));
      card.append(note(cp.prompt,"fine"),saved?note("参数已更新，请重新规划。","diagnostic"):row);
      return card;
    }
    const p=s.meta.parameters, five=goal.library_years===5;
    const budget=five?p.planning.total_yuan:p.budget_yuan;
    const capped=five && p.planning.annual_yuan.some(v=>v!=null);
    const money=input("budget",five?"五年总额 / 万元":"年度预算 / 万元",budget==null?"":budget/10000,
      {required:!capped && goal.investment_yuan==null,min:five?0:.000001,placeholder:capped?"按逐年上限":"待填写"});
    const target=input("target","达标里程占比 / %",p.planning.target_percent,{min:0,max:100,placeholder:"按技术等级"});
    const width=input("width","估算宽度 / 米",p.width_m,{min:.000001,placeholder:"不估算"});
    const submit=Object.assign(el("button","primary",saved?"按已保存参数继续":"保存参数并继续",icon("arrow")),{type:"submit"});
    const form=el("form","hitl-parameters",el("div","mission-fields",money,target,width),
      note("目标留空时按技术等级确定。仅在原表计量不足时使用估算宽度，留空可关闭估算。","fine"),
      capped && note("仍遵守已设置的逐年上限，可在完整参数中调整。","fine"),
      goal.investment_yuan!=null && note("本轮采用单独指定的 "+wan(goal.investment_yuan)+"。","fine"),
      el("div","mission-actions",submit,button("查看完整参数",edit,"link","filter")));
    let dirty=!saved;
    form.addEventListener("input",()=>{dirty=true;submit.textContent="保存参数并继续";});
    form.addEventListener("submit",event=>{
      event.preventDefault();
      if (s!==state() || s.hitl?.checkpoint_id!==cp.checkpoint_id) return;
      const amount=numeric(money.lastChild);
      const yuan=amount==null?null:Math.round(amount*1e6)/100;
      const parameters={...p,width_m:numeric(width.lastChild),
        planning:{...p.planning,target_percent:numeric(target.lastChild)}};
      if (five) parameters.planning.total_yuan=yuan;
      else parameters.budget_yuan=yuan;
      return send("确认项目参数并继续",null,{choice:"confirm_parameters",checkpoint_id:cp.checkpoint_id},dirty?parameters:null);
    });
    card.append(form);
    return card;
  }
  async function preview(card,trigger) {
    const s=state();
    trigger.disabled=true;
    try {
      const page=await api(sessionURL("/candidates/"+encodeURIComponent(card.candidate_id)+"/preview"),
        {expected_version:card.parameter_version,selection_digest:card.selection_digest});
      if (s!==state()) return;
      s.libraryPage=page;
      const {horizon,metric,route_id,strategy,decay_model,investment_yuan}=page.summary;
      s.libraryChoice={horizon,metric,route_id,strategy,decay_model,investment_yuan};
      s.libraryFilters={};s.previewFromChat=false;
      await openTab("library");
    } finally {trigger.disabled=false;}
  }
  function previewButton(c,title,cls) {
    const b=button(title,()=>preview(c,b),cls,"stack");
    return b;
  }
  function recommendation(turn,cp,active) {
    const p=turn.recommendation, cards=turn.candidate_summaries, cid=p.recommended_candidate_id;
    const chosen=cards.find(c=>c.candidate_id===cid), stale=state().meta.parameter_version!==p.parameter_version;
    const available=active && !stale;
    const card=el("section","mission-card recommendation-card",el("div","mission-heading",
      tag(available?"待采纳":"历史建议",available?"verified":"neutral"),
      el("h3","",(chosen.selected_available?"主推方案 ":"优先核查清单 ")+cid+" · "+chosen.title)),
      note([turn.review_goal?.route_id || "全项目",chosen.horizon===1?"年度":"五年",chosen.metric,
        chosen.selected_available?wan(chosen.spend_yuan):"仅列需求"].join(" · "),"mission-scope"));
    const reason=r=>[r.summary,...references(r).map(id=>reference(turn,id))];
    if (p.warnings.length) card.append(note(p.warnings.join(" "),"diagnostic"));
    card.append(el("h4","","推荐理由"),el("ol","mission-reasons",p.reasons.map(r=>el("li","",reason(r)))));
    const alternatives=cards.filter(c=>c.candidate_id!==cid);
    const [field,label]=objectives[chosen.strategy] || [], unit=chosen.metric_units?.[field];
    const comparison=table(["方案","支出 / 万元","达标 / 公里·年","缺口 / 公里·年","每万元改善量",
      ...(unit?[label+" / "+unit]:[])],
      cards.map(c=>[el("span","",el("strong","",c.candidate_id+" "+c.title),c.candidate_id===cid && tag("主推")),
        c.selected_available?number(c.spend_yuan/1e4,4):"未试排",
        ...["passed_km_year","shortfall_km_year","improvement_per_wan",...(unit?[field]:[])].map(k=>
          c.selected_available && c[k]!=null?number(c[k],3):"—")]));
    comparison.setAttribute("aria-label","候选方案对比");
    card.append(el("h4","","候选方案对比"),comparison,note("改善量按每万元费用现值对应的分·公里·年计算。","fine"));
    if (p.rejected_alternatives.length) card.append(disclosure("备选取舍",...p.rejected_alternatives.map(a=>
      el("p","",el("b","",a.candidate_id+"　"),reason(a.reason)))));
    for (const a of p.next_actions) card.append(el("div","mission-next",tag(a.level),el("span","",a.action,reference(turn,a.receipt_id))));
    if (available) {
      const row=el("div","mission-actions",previewButton(chosen,"查看主推项目库","primary"));
      for (const c of alternatives) row.append(previewButton(c,"查看备选 "+c.candidate_id,""));
      const sensitive=p.high_sensitivity.filter(tid=>!chosen.excluded_treatments.includes(tid));
      const exclude=button("排除高敏工法再试一版",()=>send("排除高敏工法再试一版",null,
        {choice:"exclude_treatment",checkpoint_id:cp.checkpoint_id,candidate_id:cid,excluded_treatments:sensitive}));
      exclude.disabled=!sensitive.length || !cp.choices.includes("exclude_treatment");
      exclude.title=exclude.disabled?(!sensitive.length?"当前没有待排除的高敏工法":"候选已达上限"):sensitive.join("、");
      row.append(exclude,button("补录参数",edit,"link","filter"));
      card.append(row);
      if (!sensitive.length) card.append(note("当前没有待排除的高敏工法。","fine"));
    } else if (stale) card.append(note("参数已更新。请按新版本重新规划后再预览。","diagnostic"));
    if (p.disclosures.length) card.append(note(p.disclosures.join(" "),"fine"));
    return card;
  }
  function render(turn) {
    const cp=turn.hitl_checkpoint;
    const active=cp && cp.checkpoint_id===state().hitl?.checkpoint_id;
    if (turn.recommendation) return recommendation(turn,cp,active);
    if (cp) return checkpoint(turn,cp,active);
    if (turn.stop_reason==="max_steps" && turn.candidate_summaries.length) {
      const s=state();
      const available=turn.candidate_summaries.filter(c=>c.parameter_version===s.meta.parameter_version &&
        s.candidates?.some(x=>x.candidate_id===c.candidate_id && x.selection_digest===c.selection_digest));
      if (available.length) return el("section","mission-card",note(turn.answer,"diagnostic"),
        el("div","mission-actions",available.map(c=>previewButton(c,"查看候选 "+c.candidate_id,""))));
    }
    return null;
  }
  return {render,trace,display,inspect};
}
