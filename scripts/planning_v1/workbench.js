/* Inject as a WKUserScript in a non-persistent, loopback-only offline session.
   This probe acts only on the purpose-created, isolated acceptance project. */
(async()=>{
  const send = value=>window.webkit.messageHandlers.result.postMessage(value);
  const $ = selector=>document.querySelector(selector);
  const all = (selector,el=document)=>Array.from(el.querySelectorAll(selector));
  const require = (condition,message)=>{if(!condition) throw Error(message);};
  const wait = async(check,label,limit=420000)=>{
    const start=Date.now();
    while (!check()){
      if(Date.now()-start>limit) throw Error("timeout "+label);
      await new Promise(resolve=>{window.testAdvance=resolve;setTimeout(resolve,220);});
    }
    send("STEP "+label);
  };
  const control = (host,label)=>all("button",host).find(b=>b.textContent.trim()===label);
  const click = (host,label)=>{
    const el=control(host,label);
    require(el&&!el.disabled&&!el.hidden,label);
    el.click();
  };
  const change = (field,value,ev="change")=>{
    field.value=value;
    field.dispatchEvent(new Event(ev,{bubbles:true}));
  };
  const get = async path=>{
    const res=await fetch("/api/v6"+path);
    require(res.ok,"local GET "+res.status);
    return res.json();
  };
  try {
    require(location.hostname==="127.0.0.1"&&location.port!=="8788","isolated host only");
    await wait(()=>$("#mode-select")?.value==="offline"&&!$("#import-project")?.disabled,"offline",30000);
    const project=all("#project-select option").find(o=>o.textContent.includes("七线达标口径隔离核查"));
    require(project, "isolated project missing");
    change($("#project-select"),project.value);
    await wait(()=>$("#project-select").value===project.value&&!$("#new-session").disabled,"project selected");
    const old=$("#session-select").value;
    $("#new-session").click();
    await wait(()=>$("#session-select").value&&$("#session-select").value!==old&&!$("#send").disabled,"new session");
    const sid=$("#session-select").value;
    const board=$("#workspace-body");
    const metrics=[], archive=[];
    const path="/projects/"+encodeURIComponent(project.value);
    const initial=(await get(path+"/libraries")).libraries;
    for (const h of [1,5]){
      const message=h===1?"2026年度，按可评车道公里，PQI大于90为优等路，优等路率需要高于88%，反求最低养护资金。":"按原目标改为2026年至2030年五年规划，反求最低养护资金。";
      change($("#message-input"),message,"input");
      const n=all("#feed .turn").length;
      $("#send").click();
      await wait(()=>!$("#send").disabled&&(all("#feed .turn").length>n||!$("#feedback").hidden),"turn "+h);
      const turn=(await get("/sessions/"+sid)).turns.at(-1);
      const plans=turn?.receipts.filter(r=>r.ok&&r.artifact_kind==="plan") || [];
      if(plans.length!==1) send("STEP status "+JSON.stringify(turn?.receipts.map(x=>[x.tool_name,x.error?.code])));
      require(plans.length===1 && turn.delivery_status!=="incomplete","missing plan");
      const m=plans[0].artifact.key_metrics, receipt=m.template_metadata.assessment;
      require(m.horizon_years===h&&receipt.rule==="gt_gt"&&m.target_pqi==null,"wrong target or scope");
      require(receipt.years.every(r=>r.met&&r.good_m>=r.required_m&&r.evaluated_m>0),"lane audit");
      require(receipt.funding.increment_yuan===0&&m.spend_yuan>0,"incorrect bill");
      require(board.textContent.includes("路率增量")&&board.textContent.includes("过线判定分歧"),"labels");
      if(h===5) {
        require(m.route_watch?.some(row=>row.year===2030 && row.route_id==="G80" && !row.upper_can_reach)
                && board.textContent.includes("分路线复核") && board.textContent.includes("上界未达"),"weak route audit");
      }
      await wait(()=>!board.inert&&!$("#workspace-pane").classList.contains("is-updating"),"interactive "+h,15000);
      // Background WebKit views can suspend the slide-in transition until the next foreground paint.
      if(document.hidden) for(const a of document.getAnimations()) {
        if(Number.isFinite(a.effect?.getTiming().iterations)) a.finish();
      }
      send("STEP width "+[board.clientWidth,board.scrollWidth].join("/"));
      require(board.scrollWidth<=board.clientWidth+3,"canvas overflows");
      metrics.push({h,units:m.total_segments,spend:m.spend_yuan,sections:m.scheduled_sections,
                    plans:plans.length,tools:turn.receipts.map(r=>r.tool_name),digest:receipt.digest,
                    comparison:receipt.forecast.disagreement_m,rate:receipt.years.at(-1).rate_pct});
      click(board,"保存为项目库版本");
      await wait(()=>board.querySelector(".library-message code")||board.querySelector(".library-message .notice"),"save "+h);
      require(board.querySelector(".library-message code"),"not saved");
      const links=all(".library-message a",board);
      const base=links.find(a=>a.pathname.endsWith(".csv")).pathname.split("/export.")[0].slice("/api/v6".length);
      const saved=(await get(base+"?limit=1")).summary;
      require(/^[a-f0-9]{64}$/.test(saved.planning_evidence_sha256),"missing version evidence");
      require(saved.template_metadata.assessment.digest===receipt.digest && saved.spend_yuan===m.spend_yuan,"receipt replay");
      const audit=await get(base+"/section_audit");
      require(audit.counts_match&&audit.cost_matches,"saved section audit");
      archive.push(base);
      for(const suffix of [".csv",".xlsx"]){
        const node=links.find(a=>a.pathname.endsWith(suffix));
        require(node?.pathname?.startsWith("/api/v6/projects/"),"export links");
        const result=await fetch(node.pathname);
        const file=await result.blob();
        require(result.ok && file.size>100000,"export failed "+suffix);
        if(suffix===".csv") {
          const header=(await file.slice(0,12000).text()).split("\n",1)[0];
          require(header.includes("2026年分项回升与后续衰减")&&header.includes("2026年计价依据"),"recovery columns");
        }
        send("STEP verified "+h+suffix);
      }
    }
    $("#project-libraries").click();
    const pane=$("#drawer");
    await wait(()=>pane.querySelector('select[aria-label="续编方式"]'),"saved revision controls");
    const form=pane.querySelector('select[aria-label="续编方式"]').closest("details");
    form.open=true;
    click(form,"试排并查看变更");
    await wait(()=>!control(form,"试排并查看变更").disabled,"locked first year");
    require(control(form,"确认另存为新版本")&&!control(form,"确认另存为新版本").disabled,"revision unavailable");
    click(form,"确认另存为新版本");
    await wait(()=>pane.textContent.includes("已另存为"),"new revision");
    const versions=(await get(path+"/libraries")).libraries;
    const version=versions.find(v=>v.parent_library_id===archive.at(-1).split("/").at(-1));
    require(version&&version.locked_through_year===2026,"locked revision missing");
    const evidence=await get(path+"/libraries/"+version.id+"?limit=1");
    require(evidence.summary.planning_evidence_sha256?.length===64,"locked evidence");
    pane.close();
    change($("#message-input"),"2026年度按原目标反求最低养护资金","input");
    const n=all("#feed .turn").length;
    $("#send").click();
    await wait(()=>control(document,"停止本轮")&&!control(document,"停止本轮").disabled,"stop control",45000);
    click(document,"停止本轮");
    await wait(()=>!$("#send").disabled&&all("#feed .turn").length>n,"cancelled");
    const stopped=(await get("/sessions/"+sid)).turns.at(-1);
    require(stopped.delivery_status==="incomplete"&&!stopped.receipts.some(r=>r.deliverable&&r.artifact_kind==="plan"),"cancelled output");
    const before=await get(path+"/parameters");
    const changeProfile=async(value)=>{
      $("#project-parameters").click();
      await wait(()=>pane.open&&pane.querySelector('option[value="gd_strict_v1"]'),"project settings",30000);
      const profile=pane.querySelector('option[value="gd_strict_v1"]').parentElement;
      change(profile,value);
      click(pane,"保存参数");
      await wait(()=>!pane.open&&!$("#project-parameters").disabled,"version switch",30000);
      const after=await get(path+"/parameters");
      require((after.parameters.planning.inversion_profile||"")===value,"profile was not saved");
      return after;
    };
    require(!before.parameters.planning.inversion_profile,"expected clean trial project");
    const switched=await changeProfile("gd_strict_v1");
    require(switched.expected_version!==before.expected_version,"missing parameter version");
    const reverted=await changeProfile("");
    require(!reverted.parameters.planning.inversion_profile,"profile rollback");
    let oldRetained=false;
    if(initial.length){
      const earlier=initial.at(-1);
      const previous=await get(path+"/libraries/"+earlier.id+"?limit=1");
      require(previous.summary.spend_yuan===earlier.spend_yuan,"old library mutated");
      oldRetained=true;
    }
    const frozen=await get(archive[0]+"?limit=1");
    require(frozen.summary.template_metadata.assessment.digest===metrics[0].digest,"historical replay changed");
    send("OK "+JSON.stringify({metrics,locked_preview:true,revision_saved:true,section_audit:true,
      version_digest:true,cancelled:true,profile_switch_and_revert:true,previous_library_kept:oldRetained,
      route_diagnostic:true,annual_recovery_columns:true,
      production_service_used:false}));
  } catch(error){
    send("FAIL "+error.message.slice(0,150));
  }
})();

