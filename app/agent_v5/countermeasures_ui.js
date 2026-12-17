// Evidence, single-unit trials, and saved scenarios all use the same treatment IDs.
export const decayModels = [["markov","马尔可夫链"],["modified_s","修正 S 曲线"],
  ["exponential","负指数曲线"],["piecewise","分阶段折线"]];
export const modelName = key => decayModels.find(x=>x[0]===key)?.[1] || "马尔可夫链";

export function countermeasuresUI(ui) {
  const { $, el, tag, note, panel, disclosure, details, button, table, select, number, wan, extent,
    view, drawer, openTab, grid, chart, scale, svgNode, txt, loading, revision, state } = ui;
  const surface = p => ({asphalt:"沥青",cement:"水泥混凝土"})[p] || "路面待核";
  const years = a => a ? [...new Set(a)].join("～")+" 年" : "待补";
  const labels = {pci:"PCI",rqi:"RQI",rdi:"RDI",sri:"SRI"};
  const recovery = spec => spec ? Object.entries(spec.recovery).map(([k,v])=>labels[k]+" "+number(v*100,1)+"%").join("，") : "待补效果参数";
  const range = s => s ? [...new Set([s.price_lo,s.price_hi])].join("～")+" 元/㎡" : "未计价";
  const stage = node => node.scenario ? "有试算参数" : node.active ? "待补参数" : "知识条目";
  const severity = {light:"轻",medium:"中",heavy:"重",none:"不分级"};
  const prose = text=>text.replace(/\$(\d+)\^\{\\circ\}\$\s*C/g,"$1 ℃").replaceAll("\\~","～").replace("$^{b}$","注 b　");
  const book = async s => {
    if (!s.book) s.book=await view("countermeasures");
    return s.book;
  };

  function evidence(node, check) {
    const p=node.scenario, g=node.guidance, standard=node.standard_life || p?.standard_life;
    const box=el("div","method-info",el("div","tagline",tag(stage(node),p?"verified":"neutral"),
      g && tag(g.family),node.rule_treatment!==node.id && tag("同族规则类比","warn")));
    if (check) {
      if (check.obstacle_labels?.length) box.append(note("阻碍条件　"+check.obstacle_labels.join("、"),"diagnostic"));
      if (check.missing_labels?.length) box.append(note("需复核　"+check.missing_labels.join("、"),"fine"));
      if (check.outside?.length) box.append(note("项目筛选指标　"+check.outside.join("、").toUpperCase(),"fine"));
      if (check.distress_links?.length) box.append(...check.distress_links.map(x=>note(x.distress+"　"+x.condition_note+" · "+x.evidence_clause_number,"fine")));
    }
    if (g) {
      box.append(el("h4","minor-title","适用范围"),note(g.description,"excerpt"),
        note("JTG/T 5142-01—2021 第 "+g.clause+" 条 · "+g.source,"fine"));
      if (check?.context?.grade) box.append(note("本单元技术等级　"+check.context.grade,"scenario-note"));
      if (check?.context?.traffic_load_class) box.append(note("交通荷载等级　"+check.context.traffic_load_class+
        " · "+(check.context.load_fit || "请核对表 4.4.1 的分级"),"fine"));
      if (check?.context?.required_preparation?.length) box.append(note("表 4.4.3 中各程度均需预处理　"+
        check.context.required_preparation.join("、")+"。须核实局部工程量和费用。","diagnostic"));
      const prep=check?.context?.preparation || [];
      if (prep.length) box.append(note("该单元有病害数量记录。严重程度需要单独确认。","fine"),
        table(["病害","程度","预处理"],prep.map(x=>[x.distress,x.severity,x.action])));
      if (g.construction) box.append(note(prose(g.construction),"fine"));
      box.append(disclosure("等级、交通荷载、路面功能和预处理表",
        table(["等级或功能","适用性"],Object.entries({...g.fit,...g.functions})),
        table(["病害","程度","表 4.4.3"],g.preparation.map(x=>[x.distress,x.severity,x.action])),
        note("表 4.4.1～4.4.3。须结合各表注和工法条款核对，免预处理不等于满足全部施工条件。","fine")));
    }
    const thresholds=(node.rules||[]).flatMap(rule=>(rule.limits||[]).map(row=>[
      rule.standard+" "+rule.clause,row.label,row.indicators.join("、"),row.operator+" "+row.value,
      row.level==="advisory_soft"?"建议值":"筛选条件"]));
    if (thresholds.length) box.append(disclosure("按技术等级查路况阈值",
      table(["规范与表号","技术等级","指标","分值","规则用途"],thresholds),
      ...(g?.notes||[]).map(line=>note(prose(line).replaceAll("$","").replaceAll("\\leqslant","≤").replace("^{a}","a"),"fine")),
      note("本表列出已审核的分级条件。病害处治和结构条件需结合下方条款核查。","fine")));
    if (standard) box.append(note("规范参考年限　"+years(standard.years)+" · "+standard.source+" · "+standard.family+
      (standard.analogue?"（同族类比）":""),"scenario-note"));
    if (node.design_ranges?.length) box.append(note("表 13.0.3 设计年限　"+
      node.design_ranges.map(r=>[r.variant,years(r.years)].filter(Boolean).join(" ")).join("，")+
      "。有设计要求时以设计为准。","fine"));
    if (p) box.append(el("h4","minor-title","计价与养护后表现"),table(["取值项","本项目采用值"],[
      ["单价",range(p)],["价格来源",p.price_source || p.source_ref],["计价说明",p.price_proxy || "参考价"],
      ["进场费",number(p.setup_yuan,2)+" 元/段"],["最短施工长度",number(p.min_length_m)+" m"],["长度依据",p.length_source||"见工法表"],
      ["采用年限",years(p.life_years)],["年限依据",p.life_source],["恢复比例",recovery(p)],["恢复比例依据",p.recovery_source]]),
      note("施工年按距满分的差值恢复，增量在采用年限下限内逐年减至零。恢复比例为情景参数。","fine"));
    if (node.references?.length) box.append(disclosure("费用原表与寿命记录",table(["类别","原表文字","审核","位置"],
      node.references.map(r=>[r.kind==="cost"?"单价":"年限",r.text,r.status==="approved"?"已审核":"待核实",r.locator]))));
    if (node.rules?.length) box.append(disclosure("已审核规则与条款路径",...node.rules.map(r=>
      el("div","rule-path",el("b","",r.standard+" "+r.clause),note(r.locator,"fine"),
        r.excerpt && disclosure("核对规范原文",el("pre","rule-excerpt",r.excerpt),note(r.source,"fine")),
        note(node.rule_treatment+" → "+r.rule_id+" → "+r.clause_id,"fine"),
        r.related?.length>0 && details("关联条款与证据",r.related)))));
    else box.append(note("尚无可用于当前决策的审核规则，仅供查阅。","fine"));
    return box;
  }

  function investigations(items, pavement, stageName) {
    const sets=items.filter(x=>(!pavement || x.pavement_type===pavement) &&
      (!stageName || (stageName==="预防养护" ? x.stage==="预防养护" : x.stage!=="预防养护")));
    return el("div","investigations",note("按具体调查结果选取同一行的技术方案。未确认的条件不计入可实施备选数。","fine"),
      ...sets.map(x=>disclosure("表 "+x.id+"　"+surface(x.pavement_type)+" · "+x.distress,
        note(x.condition,"excerpt"),el("ol","",x.methods.map(m=>el("li","",m))),note(x.locator,"fine"))));
  }

  function unitOptions(items, ids, surface, shortfall) {
    const matches=items.filter(x=>ids.includes(x.id));
    if (!matches.length) return null;
    if (!shortfall) return disclosure("核查本单元的备选条件 · 附录 B",investigations(matches,surface));
    return el("div","method-info",el("h4","minor-title","待调查的技术备选 · JTG/T 5310—2026 附录 B"),
      note("按每一行的调查结果分别核查。不同条件下的方案不能合并计数，也不计入试排资金。","fine"),
      table(["表及序号","病害或类型","需符合的调查结果","本条件下的备选方案"],
        matches.map(x=>[x.id,x.distress,x.condition,el("ol","",x.methods.map(m=>el("li","",m)))])));
  }

  function diagnosis(node,b) {
    if (!node) return null;
    const related=node.methods.map(link=>{
      const m=b.methods[link.treatment_id];
      return m && disclosure(m.name+"　"+link.target_severities.map(x=>severity[x]||x).join("、"),
        note(link.condition_note,"excerpt"),note(link.evidence_clause_number+" · "+link.locator,"fine"),evidence(m));
    });
    return el("div","method-info",node.causes.length>0 && el("h4","minor-title","可能病因与核查依据"),
      ...node.causes.map(x=>disclosure(x.layer+" · "+x.source,note("典型表现　"+x.signs,"fine"),
        note("可能原因　"+x.hypotheses,"excerpt"),note("现场核查　"+x.investigate,"fine"),note(x.locator,"fine"))),
      el("h4","minor-title","有条件的养护对策"),...related,
      !related.length && note("缺少已审核的病害关联。可以对照附录 B 核查病害程度和结构调查结果。","fine"),
      disclosure("查阅 JTG/T 5310—2026 附录 B",investigations(b.conditions,node.pavement_type)));
  }

  async function tab(s,version) {
    const b=await book(s);
    if (version!==revision()) return;
    const nodes=Object.values(b.methods), idx=Object.values(b.distresses);
    const items=el("div","book-list");
    const search=Object.assign(el("input"),{type:"search",placeholder:"工法、病害或条款",value:s.bookQuery || ""});
    const disease=select("book-disease","按病害查对策",[["","全部病害"],...idx.map(d=>[d.id,surface(d.pavement_type)+" · "+d.name])],s.disease || "",render);
    const category=select("book-stage","工法范围",[["","全部工法"],["active","已审核规则"],["priced","可试算"],["missing","待补参数"]],s.methodScope || "",render);
    const life=b.design_lives;
    const box=panel("book","养护对策库",el("div","method-controls",disease,category,el("label","","查找",search)),
      note(b.price_basis,"fine"),disclosure("沥青路面年限依据 · 预防养护、功能性修复与结构性修复",
        note(prose(life.preventive),"fine"),table(["技术等级","功能性修复预期使用年限","结构性修复设计年限"],
          Object.entries(life.structural).map(([k,value])=>[k,life.functional[k]+" 年",value+" 年"])),
        note(life.source+"。结构性修复设计年限用于结构验算，不能直接用作工法恢复持续时间。","fine"),
        table(["预防养护措施","工艺","设计年限"],Object.entries(b.preventive_design).flatMap(([k,values])=>
          values.map(x=>[k,x.variant || "—",years(x.years)]))),
        note("JTG/T 5142-01—2021 表 13.0.3 用于未明确设计年限时的后评估。交通荷载高时宜靠下限，低时宜靠上限。","fine"),
        table(["预防养护措施","预期使用年限"],Object.entries(b.expected_life).map(([k,v])=>[k,years(v)])),
        note("JTG 5421—2018 表 5.5.2-1 给出预期使用年限。试算优先用该表的对应项，表内未列工法再查设计年限。","fine")),
      assumptions(b.assumptions),items);
    function render() {
      s.bookQuery=search.value;
      s.methodScope=category.lastChild.value;
      s.disease=disease.lastChild.value;
      const d=b.distresses[s.disease], text=search.value.trim().toLowerCase();
      const matches=nodes.filter(n=>(!s.methodScope || (s.methodScope==="active" ? n.active : s.methodScope==="priced" ? !!n.scenario : n.active && !n.scenario)) &&
        (!d || d.methods.some(x=>x.treatment_id===n.id)) &&
        [n.name,n.guidance?.family,n.guidance?.description,...n.rules.map(r=>r.standard+" "+r.clause),
          ...idx.filter(i=>i.methods.some(m=>m.treatment_id===n.id)).map(i=>i.name)].join(" ").toLowerCase().includes(text))
        .sort((a,b)=>Number(!!b.scenario)-Number(!!a.scenario)||Number(b.active)-Number(a.active)||a.name.localeCompare(b.name,"zh-CN"));
      items.replaceChildren(note("显示 "+matches.length+" 项。全库 "+nodes.length+" 项，其中 "+nodes.filter(n=>n.active).length+
        " 项关联已审核规则，"+nodes.filter(n=>n.scenario).length+" 项有试算参数。","caption-line"));
      if (d) items.append(disclosure("病因和适用条件 · "+d.name,diagnosis(d,b)));
      if (matches.length) items.append(table(["工法与证据","规则与参数","参考单价","采用或参考年限","PCI 恢复比例"],
        matches.map(m=>[button(m.name,()=>drawer(m.name,evidence(m)),"link"),tag(stage(m),m.scenario?"verified":"neutral"),
          range(m.scenario),years(m.scenario?.life_years || m.standard_life?.years),m.scenario?number(m.scenario.recovery.pci*100,1)+"%":"待补"])));
      else items.append(note("当前筛选下没有对应条目。可展开病因与条件，或切换工法范围。"));
    }
    search.oninput=render;
    render();
    if (s.meta.parameters) box.querySelector(".head").append(button("补录工法参数",()=>ui.edit(s,3),"","filter"));
    $("bench").replaceChildren(box,panel("stack","典型养护对策 · 附录 B",
      disclosure("预防养护",investigations(b.conditions,null,"预防养护")),
      disclosure("功能性与结构性修复",investigations(b.conditions,null,"修复"))));
  }

  function assumptions(data) {
    const costs={marking:"标线",cleaning:"清扫",PRE_MICRO_RUT_FILL:"微表处车辙填充",
      PRE_DEEP_RUT_REPAIR:"深车辙处治",PRE_SEVERE_DISTRESS_REPAIR:"严重病害处治"};
    const profiles=Object.entries(data.pqi_weights).flatMap(([type,grades])=>Object.entries(grades).map(([g,w])=>
      [surface(type),ui.importedValue("highway_grade",g),...["pci","rqi","rdi","pbi","sri"].map(k=>w[k]??"—")]));
    return disclosure("综合指标、附属费用和研究参数",
      table(["路面","技术等级","PCI","RQI","RDI","跳车 PBI","SRI 或 PWI"],profiles),
      note("JTG 5210—2018 表 7.4.3。原表无 PQI 时，仅在应计分项齐备时重算。SRI 和 PWI 取其一，两者都存在时采用 SRI。跳车和未标定的 PWI 保持不变。","fine"),
      note("JTG 5421—2018 第 5.3.1～5.3.3 条和 JTG/T 5142-01—2021 第 6.2.8 条要求考虑施工最小长度。具体米数与进场费为研究或项目参数。","fine"),
      table(["附属或预处理项目","费用 / 元·㎡⁻¹"],Object.entries({...data.ancillary,...data.pretreatment}).map(([k,v])=>[costs[k]||k,v])),
      note("附属费和预处理费采用 treatment_lcca_catalog.yaml 中的研究假设。各段进场费见工法详情。","fine"),
      table(["分项","无配对时年损耗 / 分","养护效益权重"],Object.entries(data.benefit_weights).map(([k,v])=>
        [labels[k],data.annual_loss[k]??"按所选模型",v])),
      note("年损耗和养护效益权重取自 decision_v3.yaml。规范给出计算方法，未指定统一的分项效益权重。","fine"));
  }

  function navigate(s,r,year) {
    $("drawer").close();
    if (year!==s.meta.years.at(-1)) {
      s.area={route_id:r.route_id,segment_id:r.segment_id,as_of_year:year};
      return openTab("region");
    }
    s.route=r.route_id;s.segment=r.segment_id;s.strip=null;
    return openTab("forecast");
  }

  function damage(s, data) {
    if (!data.distresses?.length) return null;
    const show=async (d,offset=0)=>{
      const wait=loading("正在关联评定单元与规范条款…");
      drawer(d.name+" · "+surface(d.pavement_type),wait);
      try {
        const [b, response]=await Promise.all([book(s),view("distress",{...data.scope,as_of_year:data.as_of_year,key:d.key,offset})]);
        if (state()!==s || !wait.isConnected) return;
        const row=response.distresses[0];
        const directions=x=>[x.direction_code,x.lane_code].filter(Boolean).join(" · ") || "原表未分";
        const prev=button("上一页",()=>show(d,offset-30)),next=button("下一页",()=>show(d,offset+30));
        prev.disabled=!offset;next.disabled=offset+row.locations.length>=row.units;
        const locations=el("div","",el("div","flex",note(number(row.units)+" 个单元，合计 "+number(row.quantity,2)+" "+row.unit,"fine"),prev,next),
          table(["路线 / 桩号","方向 · 车道","数量 / "+d.unit,"PCI","RQI","RDI","车辙 mm","交通量 / 重车","原表位置"],
            row.locations.map(x=>[button(x.route_id+" "+extent(x),()=>navigate(s,x,data.as_of_year),"link"),directions(x),number(x.quantity,2),
              number(x.pci_standard_t,2),number(x.rqi_t,2),number(x.rdi_t,2),number(x.rut_depth_mm,2),
              x.traffic_year ? x.traffic_year+" 年 "+number(x.natural_traffic_veh_per_day)+" / "+number(x.heavy_vehicle_veh_per_day) : "—",x.source_locator])));
        drawer(d.name+" · "+surface(d.pavement_type),note("按记录数量从大到小排列。点击桩号查看单元，病害数量不能直接判定成因和严重程度。","fine"),
          locations,diagnosis(b.distresses[row.distress_id],b));
      } catch(e) { if (wait.isConnected) wait.replaceWith(note(e.message,"error")); }
    };
    return disclosure("病害、位置与初步诊断 · "+data.distresses.filter(x=>x.units).length+" 组有记录",
      note("计量面积和裂缝长度分开统计。单元数只计数量大于零的记录，同一单元可有多种病害。","fine"),
      table(["路面","病害","涉及单元","合计数量","未提供","数量最大的位置","关联工法"],
        data.distresses.map(d=>[surface(d.pavement_type),button(d.name,()=>show(d),"link"),number(d.units),
          d.quantity==null?"—":number(d.quantity,2)+" "+d.unit,number(d.missing),
          d.locations[0]?d.locations[0].route_id+" "+(d.locations[0].direction_code || "")+" "+extent(d.locations[0]):"—",
          d.methods.length?d.methods.length+" 项":"核查附录 B"])));
  }

  function curves(d, options, key="pci") {
    const score=key==="score", label=score?d.metric:key.toUpperCase();
    const base=score?d.score_path:key==="pci"?d.pci_path:d.components[key].slice(1);
    const first=score?d.current_score:key==="pci"?d.current_pci:d.components[key][0];
    const picks=options.filter(Boolean).map(o=>({name:o.name,year:o.year??d.year,values:score?o.score_path:key==="pci"?o.pci_path:o.component_paths[key]}));
    if (!base?.length || base.some(x=>x==null)) return note("没有可用的同口径衰减轨迹。仍可查阅工法适用条件和所需调查资料。","diagnostic");
    const rows=[{name:"不新增养护",values:base},...picks];
    const steps=[d.origin,...d.years], values=[first,...rows.flatMap(r=>r.values)].filter(v=>v!=null);
    const low=Math.max(0,Math.floor(Math.min(...values)-3)),high=Math.min(100,Math.ceil(Math.max(...values)+3));
    const x=scale(0,d.years.length,65,594),y=scale(low,high,184,31);
    const svg=chart(218,"各工法实施前后 "+label+"，灰色虚线为不新增养护");
    grid(svg,low,high,y);
    for (const year of new Set(picks.map(o=>o.year))) {
      const j=steps.indexOf(year);
      if (j<=0) continue;
      svg.append(svgNode("rect",{x:x(j)-7,width:14,y:23,height:168,fill:"#dbeee6"}),txt(x(j),14,"实施年"));
    }
    const colors=["#526c69","#007968","#ae5819"];
    for (let i=0;i<rows.length;i++) {
      const line=rows[i], series=[first,...line.values], j=steps.indexOf(line.year);
      const trace=series.map((value,k)=>[x(k),y(value)]);
      if (i>0 && j>0) trace.splice(j,0,[x(j),y(base[j-1])]);
      svg.append(svgNode("polyline",{points:trace.slice(i && j>0?j:0).map(p=>p.join(",")).join(" "),
        fill:"none",stroke:colors[i],"stroke-width":i?2.6:1.9,"stroke-linejoin":"round","stroke-dasharray":i===0?"5 4":i===2?"9 3":"none"}));
      series.forEach((v,k)=>{
        if (i && k<j) return;
        const dot=svgNode("circle",{cx:x(k),cy:y(v),r:i===2?3.3:4.1,fill:colors[i],stroke:"#fff","stroke-width":1.2});
        dot.append(svgNode("title",{},line.name+" · "+steps[k]+" 年 "+number(v,2)));
        svg.append(dot);
      });
    }
    steps.forEach((year,k)=>svg.append(txt(x(k),208,year)));
    const same=picks.length===2 && picks[0].values.every((v,k)=>Math.abs(v-picks[1].values[k])<1e-7);
    return el("div","scenario-chart",ui.legend(rows.map((r,i)=>[r.name,colors[i]])),svg,
      same && note("这两项工法的 "+label+" 曲线重合，请同时比较造价和其他指标。","scenario-note"),
      table(["年度 · "+label,...rows.map(r=>r.name)],d.years.map((yr,k)=>[yr,...rows.map(r=>number(r.values[k],2))])));
  }

  function benefits(d,selected) {
    const keys=Object.keys(d.benefit_weights);
    const missing=keys.filter(k=>!d.components[k]);
    const percent=n=>n==null?"—":number(100*n,3)+"%";
    const inputs=Object.entries(d.component_fits).map(([k,x])=>[k.toUpperCase(),
      x.model==="research"?"研究年损耗":x.model==="linear"?"相邻年平均损耗":modelName(x.model),
      number(x.pairs)+(x.pooled_grades?" · 同路面合并等级":""),
      x.rates?x.rates.map(r=>number(r,3)).join(" / "):x.a1!=null?"a₁ = "+number(x.a1,6):number(x.annual_loss,3)+" 分/年"]);
    return disclosure("分项效益与衰减参数 · JTG/T 5142-01—2021 附录 A",
      selected.length>0 && table(["工法","PCI","RQI","SRI","RDI","养护效益指数"],selected.map(m=>[m.name,
        ...["pci","rqi","sri","rdi"].map(k=>percent(m.benefits[k]?.standardized)),percent(m.pbi_benefit)])),
      note("按 A.2 计算各分项曲线增加面积与无新增养护曲线面积之比。起报年至第五年末按相邻点梯形积分，实施时垂直恢复，施工前不计改善。","fine"),
      d.year===d.years.at(-1) && note("实施点位于分析期末，没有后续积分区间，期内面积增量为 0。","fine"),
      missing.length>0 && note("缺少 "+missing.map(k=>k.toUpperCase()).join("、")+" 轨迹，保留可算的分项效益。","fine"),
      note("养护效益指数的研究权重为 "+keys.map(k=>k.toUpperCase()+" "+d.benefit_weights[k]).join("，")+
        "。仅四项面积均有效时汇总，与路面跳车指数分开。","fine"),
      inputs.length>0 && table(["分项","衰减形式","实测配对","拟合参数"],inputs));
  }

  function compare(s,d,b) {
    if (s.trialSegment!==d.segment_id) {
      s.methodA=s.methodB=null;
      s.trialSegment=d.segment_id;
    }
    const change=(k,v)=>{s[k]=v;return openTab("forecast",false);};
    const methods=d.methods.filter(m=>m.pci_path);
    const byId=id=>methods.find(m=>m.id===id);
    const eligible=methods.filter(m=>m.state==="可比选");
    const first=byId(s.methodA) || eligible[0];
    const second=byId(s.methodB) || eligible.find(m=>m.family!==first?.family);
    const choices=methods.map(m=>[m.id,m.name+(m.state==="可比选"?"":" · "+(m.state==="仅作假设"?m.state:m.state+"，仅作假设"))]);
    const a=select("method-a","对策一",[["","仅看基线"],...choices],s.methodA===""?"":first?.id || "",refresh);
    const c=select("method-b","对策二",[["","不叠加"],...choices],s.methodB===""?"":second?.id || "",refresh);
    const controls=el("div","method-controls",
      select("forecast-model","衰减模型",decayModels,d.decay_model,v=>change("decayModel",v)),
      select("intervention-year","实施年份",d.years.map(y=>[y,y+" 年"]),d.year,v=>change("interventionYear",+v)),a,c);
    const variables=[["pci","PCI · 路面损坏"],["rqi","RQI · 平整度"],["rdi","RDI · 车辙"],["sri","SRI · 抗滑"]]
      .filter(([key])=>key==="pci" || d.components[key]);
    if (d.score_path.every(x=>x!=null)) variables.push(["score",d.metric+" · 目标指标"]);
    const metric=select("curve-metric","曲线指标",variables,s.curveMetric || "pci",refresh);
    const plot=el("div"),info=el("div","method-sources");
    function refresh() {
      s.methodA=a.lastChild.value;
      if (s.methodA===c.lastChild.value) c.lastChild.value="";
      s.methodB=c.lastChild.value;
      const selected=[byId(s.methodA),byId(s.methodB)].filter(Boolean);
      s.curveMetric=metric.lastChild.value;
      plot.replaceChildren(curves(d,selected,s.curveMetric));
      info.replaceChildren(benefits(d,selected),...selected.map(m=>{
        const n=b.methods[m.id], p=n.scenario;
        const cost=m.unit_costs;
        return disclosure(m.name+"　"+(m.state==="可比选"?range(p):"仅作假设")+" · "+years(p.life_years),
          cost && note("每平方米工法单价 "+number(cost.price,2)+" 元，附属费 "+number(cost.ancillary,2)+
            " 元，预处理费 "+number(cost.pretreatment,2)+" 元。按 "+number(d.area_m2,2)+" ㎡ 估价 "+
            wan(m.estimate_yuan)+"，同一施工段另计一次进场费 "+wan(m.setup_yuan)+"。","fine"),evidence(n,m));
      }));
      if (selected.some(m=>m.state!=="可比选")) info.prepend(note("图中含假设工法。该单元在所选年未通过相应需求或工法筛查，假设曲线仅供比较。","diagnostic"));
    }
    refresh();
    const box=panel("chart","养护前后性能对比",controls,
      el("div","tagline",tag(d.decision_unit),tag(d.category),tag(d.family_count+" 类技术 · "+eligible.length+" 项可比选",d.family_count<2?"warn":"verified"),
        d.basis_year && tag("判断依据 "+d.basis_year+" 年")),
      d.trigger && note(d.trigger+" · "+d.pqi_source,"fine"),
      note(d.budget_candidate ? d.estimate_level+" · 满足同年初筛与计量条件，试排时再核施工长度和预算。"
        : "所选年未达到资金试排条件。工法曲线和单元估价供核查。","fine"),
      !eligible.length && methods.length>0 && note("本年没有通过筛查并能绘图的工法。可在对策下拉框选择假设曲线，核对希望达到的效果。","fine"),
      el("div","curve-options",metric,s.meta.years.length>2 && button("回看上一年预测",()=>ui.comparePriorYear(s,d.origin),"link","chart")),
      plot,info,note(d.note,"fine"),
      d.pending.length>0 && note("项目库待核　"+d.pending.join("、"),"fine"),
      disclosure("核对 "+d.methods.length+" 项工法的适用性和参数",
        table(["工法与证据","本年筛查","单元估价","需核查"],
          d.methods.map(m=>[button(m.name,()=>drawer(m.name,evidence(b.methods[m.id],m)),"link"),
            tag(m.state,m.state==="可比选"?"verified":"neutral"),wan(m.estimate_yuan),
            [...m.obstacle_labels||[],...m.missing_labels||[]].join("、")||"—"])),
        note(d.area_source+" · "+number(d.area_m2,1)+" ㎡　"+d.source_locator,"fine")),
      d.investigation_ids.length>0 && unitOptions(b.conditions,d.investigation_ids,d.pavement_type,d.family_count<2));
    box.querySelector(".head").append(button("养护对策库",()=>openTab("methods"),"link","book"));
    return box;
  }

  function snapshot(s,d,r) {
    if (!d.comparison) return null;
    const options=r.options || [], nodes=d.method_evidence;
    const pool=(r.technical_ids||[]).map(id=>nodes[id]?.name||id);
    const review=(r.verification_ids||[]).map(id=>nodes[id]?.name||id);
    const chosen=options.find(o=>o.id===r.method_id) || options[0];
    const second=options.find(o=>o.family!==chosen?.family);
    const saved=el("div","method-info",el("h4","minor-title",(r.comparison_year || r.demand_year)+" 年 · "+modelName(d.decay_model)),
      r.comparison_basis && note("比选依据　"+r.comparison_basis+" 年 · "+r.comparison_category+" · "+r.pqi_source,"fine"),
      note("技术备选 "+r.technical_count+" 类，同年可计价 "+r.comparable_count+" 类。"+(r.comparison_gap?"还缺 "+r.comparison_gap+" 类。":""),"fine"),
      r.distress_quantities?.length>0 && note("原表病害　"+r.distress_quantities.map(x=>x.name+" "+number(x.quantity,2)+" "+x.unit).join("、"),"fine"),
      r.linked_ids?.length>0 && note("与病害有关的工法（需核对程度与结构）　"+r.linked_ids.map(id=>nodes[id]?.name || id).join("、"),"fine"),
      pool.length>0 && note("技术备选　"+pool.join("、"),"fine"),review.length>0 && note("待补证　"+review.join("、"),"fine"));
    if (options.length) {
      const plot=el("div");
      const compareWith=select("snapshot-method","对照工法",[["","仅显示首选"],...options.filter(o=>o!==chosen).map(o=>[o.id,o.name])],second?.id || "",render);
      function render() {
        const data={...r,current_pci:r.origin_pci,origin:d.origin,years:d.years.map(y=>y.year),year:r.comparison_year};
        plot.replaceChildren(curves(data,[chosen,options.find(o=>o.id===compareWith.lastChild.value)]));
      }
      render();
      saved.append(table(["同年工法","技术类别","估价","进场费 / 段","计价依据"],options.map(o=>[o.name,o.family,wan(o.estimate_yuan),wan(o.setup_yuan),o.unit_price_source])),
        options.length>1 && compareWith,plot,...options.map(o=>disclosure("本版依据 · "+o.name,evidence(nodes[o.id],o))));
    }
    if (r.investigation_ids?.length)
      saved.append(unitOptions(d.investigation_options,r.investigation_ids,r.pavement_type,r.comparable_count<2));
    saved.append(button("按当前参数查看工法曲线",()=>{
      s.decayModel=d.decay_model;s.interventionYear=r.comparison_year || r.year;
      s.trialSegment=r.segment_id;s.methodA=chosen?.id;s.methodB=second?.id;
      return navigate(s,r,d.origin);
    },"link","chart"));
    return saved;
  }
  return {book,tab,damage,compare,snapshot,evidence,curves};
}
