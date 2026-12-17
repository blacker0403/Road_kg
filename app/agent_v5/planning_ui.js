// The editor writes only the current project's assumptions. Pricing can be copied as a snapshot.
import {decayModels, modelName} from "./countermeasures_ui.js";
import {strategies} from "./decision_review_ui.js";

export function planningUI(ui) {
  const { $, el, tag, button, select, input, table, note, panel, disclosure, details, metrics, number,
    api, query, projectURL, drawer, wan, extent, importedValue, currentRoutes, toast, openTab, loading } = ui;
  const pct = n => n == null ? "—" : number(n,2)+"%";
  const funds = n => Math.abs(n)>=1e8 ? number(n/1e8,2)+" 亿元" : wan(n);
  const metricChoices = [["PQI","PQI · 路面技术状况"],["MQI","MQI · 公路技术状况"]];
  const strategyName = key=>strategies.find(([k])=>k===key)?.[1] || key;
  const priceKeys = ["price_lo","price_mid","price_hi","setup_yuan"];
  const money = n => n == null ? "" : n / 10000;
  const read = field => field.value === "" ? null : field.valueAsNumber;
  const yuan = field => field.value === "" ? null : Math.round(field.valueAsNumber*1e6)/100;
  const amount = (id,title,n,min=0) => input(id,title,money(n),{min,step:.000001,placeholder:"未设置"});
  const index = (id,title,n,attrs={}) => input(id,title,n,{min:0,max:100,placeholder:"按规范",...attrs});
  const same = (spec,base) => priceKeys.every(key=>spec[key]===base[key]);
  const byProject = (id, suffix) => query("/projects/"+encodeURIComponent(id)+"/"+suffix);

  function priceRow(id,spec,values,limits) {
    const title = el("span");
    const controls = priceKeys.map((key,i)=>input(id+"_"+key,["下限价","中位价","上限价","进场费 / 元"][i],
      values[key],{min:i===3 ? 0 : .01,required:true}));
    const fields = controls.map(c=>c.lastChild);
    const range = el("div","grid price-fields",controls);
    const source=Object.assign(el("input"),{type:"text",value:values.source || "",maxLength:160,placeholder:"如定额、项目报价单及价格年份"});
    const set = rate => { fields.forEach((f,i)=>f.value=rate[priceKeys[i]]); source.value=rate.source || "";show(); };
    const get = () => ({...Object.fromEntries(fields.map((f,i)=>[priceKeys[i],read(f)])),source:source.value.trim() || null});
    function show() {
      const v=get();
      title.textContent = spec.name+"　"+(v.price_lo===v.price_hi ? number(v.price_mid,2) :
        number(v.price_lo,2)+" – "+number(v.price_hi,2))+" 元/㎡"+(same(v,spec) ? "" : " · 已调整");
    }
    fields.forEach(f=>f.oninput=show);
    const points = ["pci","rqi","rdi","sri","pwi"].map(k=>index(id+"_limit_"+k,k.toUpperCase()+" ≤",
      limits[k],{placeholder:"不限"}));
    const block = disclosure(title,range,el("label","","本地单价依据",source),el("div","flex",
      button("按中位价固定单价",()=>set({...get(),price_lo:read(fields[1]),price_hi:read(fields[1])}),"link"),
      button("恢复目录价",()=>set(spec),"link")),
      disclosure("可选 · 本工法的项目筛选条件",note("已填指标须同时满足。缺测时此工法暂不参与试排，规范排除条件仍然有效。","fine"),
        el("div","grid price-fields",points)));
    show();
    return {block,set,get,limits:()=>Object.fromEntries(points.filter(p=>p.lastChild.value!=="")
      .map(p=>[p.lastChild.name.split("_").at(-1),read(p.lastChild)]))};
  }

  function effectEditor(node,existing={}) {
    const id=node.id, current=node.scenario;
    const life=input(id+"_design_life","采用年限 / 年",existing.life_years,
      {min:1,step:1,placeholder:node.standard_life?"规范参考 "+[...new Set(node.standard_life.years)].join("～"):"沿用工法表"});
    const length=input(id+"_design_length","最短施工长度 / m",existing.min_length_m,{min:0,placeholder:"沿用工法表"});
    const recovery=Object.keys(current.recovery).map(k=>[k,index(id+"_design_"+k,k.toUpperCase()+" 恢复 / %",
      existing.recovery?.[k]==null?null:existing.recovery[k]*100,{placeholder:"沿用工法表"})]);
    const source=Object.assign(el("input"),{type:"text",maxLength:160,value:existing.source || "",placeholder:"设计文件、效果评估或情景依据"});
    const values=[life,length,...recovery.map(r=>r[1])];
    const hasValues=()=>values.some(c=>c.lastChild.value!=="");
    const update=()=>{source.required=hasValues();};
    for (const c of values) c.lastChild.oninput=update;
    update();
    return {block:disclosure("项目年限与效果"+(hasValues()?" · 已调整":""),
      note("只填有项目依据的项。留空时优先采用规范参考年限，其余参数沿用工法表。恢复比例按实施年距满分的差值计算。","fine"),
      el("div","grid price-fields",values),el("label","","年限与效果依据",source),
      button("恢复规范和工法表取值",()=>{for (const c of values) c.lastChild.value="";source.value="";update();},"link")),
      read:()=>hasValues()?{life_years:read(life.lastChild),min_length_m:read(length.lastChild),source:source.value.trim(),
        recovery:Object.fromEntries(recovery.filter(([,c])=>c.lastChild.value!=="").map(([k,c])=>[k,read(c.lastChild)/100]))}:null};
  }

  function matrixEditor(data, policy) {
    const groups = new Map(), rows = [];
    for (const spec of data.matrix) {
      const group = importedValue("pavement_type",spec.pavement_type)+" · "+
        spec.grades.map(k=>importedValue("highway_grade",k)).join(" / ");
      if (!groups.has(group)) groups.set(group,[]);
      const fields = [];
      for (const [key,limits] of Object.entries(spec.row)) {
        const effective = policy.preventive?.[spec.key]?.[key] ?? limits;
        const labels = key==="skid_lt" ? ["SRI 或 PWI <"] :
          [key.toUpperCase()+" ≥",key.toUpperCase()+" <"];
        const controls = [limits].flat().map((n,i)=>index(spec.key+"_"+key+"_"+i,labels[i]+"（原 "+n+"）",
          [effective].flat()[i],{required:true}));
        fields.push({key,limits,controls});
      }
      const restore = () => fields.forEach(f=>f.controls.forEach((p,i)=>p.lastChild.value=[f.limits].flat()[i]));
      const bucket=groups.get(group);
      bucket.push(el("div","matrix-row",el("div","flex",el("b","","条件 "+(bucket.length+1)),
        button("恢复原值",restore,"link")),el("div","grid price-fields",fields.flatMap(f=>f.controls))));
      rows.push({key:spec.key,fields,group});
    }
    function collect() {
      const patch = {};
      for (const row of rows) {
        const changed = {};
        for (const f of row.fields) {
          const nums = f.controls.map(p=>read(p.lastChild));
          if (nums.length===2 && nums[0]>=nums[1]) throw new Error(row.group+" 的 "+f.key.toUpperCase()+" 下限必须小于上限。");
          const v = Array.isArray(f.limits) ? nums : nums[0];
          if (JSON.stringify(v)!==JSON.stringify(f.limits)) changed[f.key]=v;
        }
        if (Object.keys(changed).length) patch[row.key]=changed;
      }
      return patch;
    }
    return {blocks:[...groups].map(([key,items])=>disclosure(key,items)),collect};
  }

  const roads=[["national","普通国道"],["provincial","普通省道"],["rural","农村公路"]];
  const grades=[["expressway","高速公路"],["class_1","一级公路"],["class_2","二级公路"],["class_3","三级公路"],["class_4","四级公路"]];
  const regions=[["east","东部"],["central","中部"],["west","西部"]];
  const checkbox=checked=>Object.assign(el("input"),{type:"checkbox",checked});

  function requirementEditor(plan,guide) {
    const list=el("div","requirements"), items=new Map();
    let serial=0;
    function add(row={}) {
      const id="req-"+(++serial)+"-";
      const ref=Object.assign(el("input"),{type:"text",required:true,maxLength:160,value:row.source || "",placeholder:"文件名称、版本和条款"});
      const metric=select(id+"metric","指标",metricChoices,row.metric || plan.metric);
      const grade=select(id+"grade","技术等级",[["","全部等级"],...grades],row.grade);
      const road=select(id+"road","管养类别",[["","全部类别"],...roads],row.road_class);
      const threshold=index(id+"target","最低路率 / %",row.target_percent,{placeholder:"按规范"});
      const mean=index(id+"mean","最低均值 / 分",row.mean);
      const block=el("div","requirement-row",el("label","","规划或管理文件",ref),
        el("div","grid",metric,grade,road,threshold,mean),
        button("移除这项要求",()=>{items.delete(id);block.remove();},"link"));
      items.set(id,()=>{
        if (read(threshold.lastChild)==null && read(mean.lastChild)==null) throw new Error("请至少填写一项文件要求的最低路率或均值。");
        if (road.lastChild.value && grade.lastChild.value==="expressway") throw new Error("高速公路不套用普通国省道或农村公路的目标。");
        return {source:ref.value.trim(),metric:metric.lastChild.value,grade:grade.lastChild.value || null,
          road_class:road.lastChild.value || null,target_percent:read(threshold.lastChild),mean:read(mean.lastChild)};
      });
      list.append(block);
      if (!row.source) ref.focus();
    }
    for (const item of plan.planning_requirements || []) add(item);
    const shown=regions.flatMap(([k,name])=>roads.slice(0,2).map(([r,title])=>[title,name,pct(guide.PQI[r][k]),pct(guide.MQI[r][k])]));
    return {block:el("div","requirements",el("h3","","规划和地方要求"),
      note("系统按技术等级匹配规范底线，再与已录入的国家、行业和地区文件逐项取高。未填适用的文件路率时，按所选分区和类别参考附录 A。","fine"),
      el("div","grid",select("planning_region","附录 A 分区",[["","未指定分区"],...regions],plan.planning_region || ""),
        select("road_class","非高速公路类别",[["auto","按 G / S 数字编码识别"],...roads],plan.road_class || "auto")),
      disclosure("JTG/T 5310—2026 附录 A 参考路率",
        table(["道路类别","地区","PQI","MQI"],[["高速公路 · 优等","全国",pct(guide.PQI.expressway),pct(guide.MQI.expressway)],
          ...shown,...Object.entries(guide.PQI.rural).map(([k,v])=>["农村 · "+k,"全国",pct(v),"另列优良中路率"])]),
        note("表 A.0.1～A.0.3。普通国省道和农村公路 PQI 采用优良路率。农村 MQI 优良中路率 "+pct(guide.rural_mqi_fair)+" 与优良路率口径不同。","fine")),
      list,button("添加文件要求",()=>add(),"link","book")),read:()=>[...items.values()].map(fn=>fn())};
  }

  function localTreatment(node,existing) {
    const id=node.id, active=checkbox(!!existing), fields=el("fieldset","scenario-fields");
    const values=existing || {};
    const price=input(id+"_unit","固定单价 / 元·㎡⁻¹",values.price_yuan_m2,{min:.01,required:true});
    const setup=input(id+"_entry","进场费 / 元",values.setup_yuan,{min:0,required:true});
    const length=input(id+"_length","最短施工长度 / m",values.min_length_m,{min:0,required:true});
    const life=input(id+"_life","采用年限 / 年",values.life_years ?? node.standard_life?.years[0],{min:1,step:1,required:true});
    const rho=["pci","rqi","rdi","sri"].map(k=>[k,index(id+"_"+k,k.toUpperCase()+" 恢复 / %",
      values.recovery?.[k]==null?null:values.recovery[k]*100,{required:true,placeholder:"有依据时填写"})]);
    const ref=Object.assign(el("input"),{type:"text",maxLength:160,required:true,value:values.source || "",placeholder:"单价、效果与工期参数的文件、年份或试算依据"});
    fields.append(el("div","grid price-fields",price,setup,length,life,...rho.map(x=>x[1])),el("label","","参数来源",ref));
    const update=()=>{fields.hidden=fields.disabled=!active.checked;};
    active.onchange=update;update();
    const lifeRef=node.standard_life;
    return {block:disclosure(node.name+(existing?" · 已补录":""),el("label","check-line",active,"启用本项目补录参数"),
      lifeRef && note(lifeRef.source+"　"+lifeRef.family+" "+[...new Set(lifeRef.years)].join("～")+" 年，初值取下限。","fine"),
      fields,disclosure("查看工法依据",ui.methods.evidence(node))),
      read:()=>active.checked ? {price_yuan_m2:read(price.lastChild),setup_yuan:read(setup.lastChild),
        min_length_m:read(length.lastChild),life_years:read(life.lastChild),source:ref.value.trim(),
        recovery:Object.fromEntries(rho.map(([k,v])=>[k,read(v.lastChild)/100]))} : null};
  }

  async function edit(s, book, done, startIndex=0, treatmentId=null) {
    const creating = Boolean(book);
    const [result,knowledge] = await Promise.all([api(creating ? query("/project_parameters") : byProject(s.meta.project_id,"parameters")),
      creating ? null : ui.methods.book(s)]);
    if (s!==ui.state() || creating && !$("onboard").open) return;
    const p = creating ? book.parameters || {width_m:3.75,rates:{}} : result.parameters;
    const catalog = result.catalog, defaults=result.planning_defaults, plan=p.planning || {};
    const supplements=new Map(Object.values(knowledge?.methods || {}).filter(n=>n.active && (!catalog[n.id] || plan.scenarios?.[n.id]))
      .map(n=>[n.id,localTreatment(n,plan.scenarios?.[n.id])]));
    const annual = plan.annual_yuan || Array(5).fill(null);
    const others = ui.projects().filter(x=>x.data_source==="project_parquet" && (creating || x.project_id!==s.meta.project_id));
    const from = select("copy-source","沿用其他项目",[["","选择已有项目"],...others.map(m=>[m.project_id,ui.projectName(m)])],"");
    const width = input("width_m","默认计价宽度 / 米",p.width_m,{min:.01,placeholder:"留空即停用估算"});
    const prices = new Map(Object.entries(catalog).map(([id,spec])=>[id,priceRow(id,spec,p.rates[id] || spec,plan.method_limits?.[id] || {})]));
    const message = el("p","fine");
    const copy = button("复制宽度和单价",async()=>{
      const source = from.lastChild.value;
      if (!source) { message.textContent="请先选择要沿用的项目。"; return; }
      copy.disabled = true;
      try {
        const other = await api(byProject(source,"parameters"));
        width.lastChild.value=other.parameters.width_m ?? "";
        let count=0;
        for (const [id,controller] of prices) {
          const value=other.parameters.rates[id] || other.catalog[id];
          if (value) { controller.set(value); count++; }
        }
        message.textContent="已复制宽度和 "+count+" 项工法价格。预算、决策目标和阈值保持本项目的设置。保存后生效。";
      } finally { copy.disabled=false; }
    });
    const year = creating ? null : s.meta.years.at(-1);
    const estimates=checkbox(plan.allow_network_estimates!==false);
    const moneyFields = el("div","parameter-section",
      others.length>0 && el("div","inherit",el("div","inherit-fields",from,copy),message),
      width,note("优先用原表面积，其次用原表宽度与桩号长度。仍缺面积时才采用项目宽度，留空关闭估算。","fine"),
      el("label","check-line",estimates,"允许结构待核或按项目宽度估算的单元参与网级试算"),
      note("按原表评定单元计量。高速及一级公路上下行分别决策，记录有车道时继续细分。缺车道的单元不复制成多条车道。","fine"),
      !creating && el("p","fine","当前按项目宽度估算 "+number(s.meta.estimated_area_count)+" 个单元。"),
      el("h3","","年度试排"),el("div","grid",amount("budget_yuan","年度养护预算 / 万元",p.budget_yuan,.000001),
        amount("voi_budget_yuan","补测预算 / 万元",p.voi_budget_yuan)),
      el("h3","","五年规划"),amount("total_yuan","五年总额 / 万元",plan.total_yuan),
      el("div","annual-grid",annual.map((v,i)=>amount("cap_"+i,(year ? year+i+1+" 年" : "第 "+(i+1)+" 年")+" / 万元",v))),
      note("五年总额与年度上限同时生效。只设总额时按需求分配，只设逐年额度时空白年份不安排支出。填 0 表示当年不安排，全部留空仅列需求与估价。","fine"));
    const confirm = Object.assign(el("input"),{type:"checkbox",name:"same_unit",checked:!!plan.mqi_same_unit});
    const maintain=checkbox(plan.maintain_current!==false);
    const requirements=requirementEditor(plan,defaults.appendix_a);
    const targets=el("div","parameter-section",el("div","grid",select("metric","优化指标",metricChoices,plan.metric || "PQI"),
      select("decay_model","默认衰减模型",decayModels,plan.decay_model || "markov")),
      el("div","grid",index("cutoff","项目达标分界 / 分",plan.cutoff),index("target_percent","期望达标里程占比 / %",plan.target_percent)),
      note("分界和目标留空时按技术等级选取。低于规范或已录入规划要求的值自动提高到相应下限。","fine"),
      table(["技术等级","分界","PQI 路率 / 均值","MQI 路率 / 均值"],Object.entries(defaults.targets).map(([name,t])=>[
        name,(t.cutoff===90 ? "优等" : "优良")+" ≥ "+t.cutoff,pct(t.PQI)+" / "+t.PQI_mean,pct(t.MQI)+" / "+t.MQI_mean])),
      note("JTG 5210—2018 表 4.0.1、4.0.2 和 JTG 5110—2023 表 3.5.2。比例按有效评定长度计算，分母和覆盖率随结果显示。","fine"),
      el("label","check-line",maintain,"同一口径的路率和均值目标不低于当前实测水平"),
      requirements.block,el("label","check-line",confirm,"我已确认 MQI 与 PQI 是同一评定单元、同一统计范围"),
      note("只提供 MQI 分级或路线级均值时请勿勾选。对齐后，推演采用路面分项变化，其余分项保持不变。","fine"));
    const matrix = matrixEditor(defaults,plan);
    const triggers=el("div","parameter-section",el("h3","","修复养护复核线"),
      note("JTG 5110—2023 第 5.2.2 条给出建议区间。这里取中等级中点 75 分作为初值，可在 70 至不足 80 分内调整。任一适用指标低于复核线时转入修复调查，RDI 用于沥青路面。","fine"),
      el("div","annual-grid",Object.entries(defaults.repair).map(([k,v])=>index("repair_"+k,k.toUpperCase()+" <",plan.repair?.[k] ?? v,{min:70,max:79.999,required:true}))),
      el("h3","","预防养护条件"),note("JTG/T 5310—2026 表 5.3.2-1、5.3.2-2。每组条件满足一行即可，同一行需全部满足。调整作为项目情景，仍核验工法适用性与安全条件。","fine"),
      ...matrix.blocks);
    const costs=el("div","parameter-section",select("cost_basis","项目库计价口径",[["hi","上限价"],["mid","中位价"],["lo","下限价"]],plan.cost_basis || "hi"),
      knowledge && note(knowledge.price_basis,"fine"),
      note("单价单位为元/㎡。可填价格区间，或输入中位价后设为固定价。标线、清扫、预处理和每段进场费另计。","fine"),
      ...[...prices.values()].map(o=>o.block));
    const effectFields=new Map();
    if (knowledge) for (const [id,controller] of prices) {
      const node=knowledge.methods[id];
      if (node?.scenario && !plan.scenarios?.[id]) {
        const adjustment=effectEditor(node,plan.effects?.[id]);
        effectFields.set(id,adjustment);
        controller.block.append(adjustment.block);
      }
      if (node) controller.block.append(disclosure("当前价格、年限和效果依据",ui.methods.evidence(node)));
    }
    if (supplements.size) costs.append(el("h3","","为已有审核规则的工法补录参数"),
      note("恢复比例针对实施年距满分的差值。已排除和待补证的工法仍须按条件核查，补录价格不会改变适用范围。","fine"),
      ...[...supplements.values()].map(x=>x.block));
    const requireAll = Object.assign(el("input"),{type:"checkbox",checked:!!plan.enforce_targets});
    targets.prepend(select("strategy","项目库默认方案",strategies,plan.strategy || "quality"));
    targets.append(el("label","check-line",requireAll,"各年度、各等级均须满足目标（硬约束）"),
      note("不勾选时，先尽量缩小技术目标缺口。设为硬约束后，覆盖不全或无可行方案时仅列需求，不生成虚假的达标方案。","fine"));
    const useLiterature=Object.assign(el("input"),{type:"checkbox",checked:plan.use_published_carbon!==false});
    const impacts=new Map();
    const impactSection=el("div","parameter-section",el("h3","","方案比较"),
      el("div","grid",index("retention","改善保留比例 / %",plan.retention_percent??80,{min:.01,required:true}),
        index("discount","年折现率 / %",(plan.discount_rate??.04)*100,{required:true})),
      note("JTG 5421—2018 附录 C 折现率参考范围为 3%～5%，当前折现率和保留比例均为项目设置。节约资金、低碳、净收益和交通服务方案使用共同的达标里程年与改善量下限。","fine"),
      input("carbon_cap","规划期排放上限 / 吨 CO₂e",plan.carbon_cap_t,{min:0,placeholder:"留空不限制"}),
      el("label","check-line",useLiterature,"采用论文中的同名工法参考值，项目输入优先"),
      note(defaults.carbon_source+"。仅计材料生产、运输、施工，不含运营阶段。参考情景不代表本地实测排放。","fine"),
      note("缺因子的工法不能进入限碳或低碳方案。要算净收益，请同时填入相对不新增养护的年通行成本节约、一次性施工干扰费。确认无干扰费可填 0。","fine"));
    for (const [id,spec] of Object.entries({...catalog,...Object.fromEntries([...supplements.keys()].map(id=>[id,knowledge.methods[id]]))})) {
      const x=plan.impacts?.[id] || {}, ref=defaults.carbon[id];
      const carbon=input("carbon_"+id,"三阶段排放 / kg CO₂e·㎡⁻¹",x.construction_kg_m2,{min:0,placeholder:ref==null ? "缺少参考值" : "参考 "+ref});
      const saving=input("saving_"+id,"年通行成本节约 / 元·㎡⁻¹",x.annual_user_saving_yuan_m2,{min:0});
      const delay=input("delay_"+id,"一次性干扰费 / 元·㎡⁻¹",x.disruption_yuan_m2,{min:0});
      const source=Object.assign(el("input"),{type:"text",value:x.source || "",maxLength:160,placeholder:"如本地区定额、核算表及年份"});
      const heading=el("span");
      const update=()=>{
        const manual=read(carbon.lastChild);
        heading.textContent=spec.name+" · "+(manual!=null ? "项目 "+manual : useLiterature.checked && ref!=null ?
          "文献 "+ref : "待补碳因子")+(manual!=null || useLiterature.checked && ref!=null ? " kg CO₂e/㎡" : "");
        carbon.lastChild.placeholder=useLiterature.checked && ref!=null ? "参考 "+ref : "无项目数据";
      };
      carbon.lastChild.oninput=update;useLiterature.addEventListener("change",update);update();
      impactSection.append(disclosure(heading,el("div","grid",carbon,el("label","","本地参数出处",source),saving,delay)));
      impacts.set(id,()=>({construction_kg_m2:read(carbon.lastChild),annual_user_saving_yuan_m2:read(saving.lastChild),
        disruption_yuan_m2:read(delay.lastChild),source:source.value.trim() || "项目设置"}));
    }
    const sections=[["宽度与资金",moneyFields],["优化目标",targets],["养护阈值",triggers],["工法与效果",costs],["投资效益",impactSection]];
    const tabs=el("div","parameter-tabs");
    const activate = i=>sections.forEach(([,block],j)=>{block.hidden=i!==j;tabs.children[j].setAttribute("aria-pressed",String(i===j));});
    sections.forEach(([name],i)=>tabs.append(button(name,()=>activate(i))));
    activate(startIndex);
    const error=el("div","error");error.hidden=true;error.setAttribute("role","alert");
    const submit=Object.assign(el("button","primary",creating ? "应用到新项目" : "保存项目参数"),{type:"submit"});
    const form=el("form","parameter-form",tabs,...sections.map(a=>a[1]),
      el("div","parameter-footer",error,el("div","flex",button("取消",()=>$("drawer").close()),submit)));
    form.noValidate=true;
    form.onsubmit=async event=>{
      event.preventDefault();
      if (form.inert) return;
      const fields=form.elements;
      const invalid = form.querySelector("input:enabled:invalid");
      if (invalid) {
        activate(sections.findIndex(([,block])=>block.contains(invalid)));
        for (let parent=invalid.parentElement;parent!==form;parent=parent.parentElement) if (parent.tagName==="DETAILS") parent.open=true;
        invalid.reportValidity();return;
      }
      error.hidden=true;
      try {
        const rates={},limits={},repair={};
        const scenarios=creating ? plan.scenarios || {} : Object.fromEntries([...supplements].map(([k,x])=>[k,x.read()]).filter(([,x])=>x));
        for (const [id,x] of prices) {
          const v=x.get();
          if (v.price_lo>v.price_mid || v.price_mid>v.price_hi) { activate(3);x.block.open=true;throw new Error(catalog[id].name+" 需满足下限价 ≤ 中位价 ≤ 上限价。"); }
          if ((!same(v,catalog[id]) || v.source) && !scenarios[id]) rates[id]=v;
          const entries=x.limits();
          if (Object.keys(entries).length) limits[id]=entries;
        }
        for (const [k,v] of Object.entries(defaults.repair)) if (read(fields["repair_"+k])!==v) repair[k]=read(fields["repair_"+k]);
        const factors=Object.fromEntries([...impacts].map(([k,get])=>[k,get()]).filter(([,x])=>
          x.construction_kg_m2!=null || x.annual_user_saving_yuan_m2!=null || x.disruption_yuan_m2!=null));
        for (const key of Object.keys(factors)) if (!catalog[key] && !scenarios[key]) {
          activate(3);throw new Error("请先补录 "+knowledge.methods[key].name+" 的工法参数，或清空该工法的效益参数。");
        }
        let requirementsData;
        try {requirementsData=requirements.read();} catch(e) {activate(1);throw e;}
        const parameters={width_m:read(fields.width_m),budget_yuan:yuan(fields.budget_yuan),
          voi_budget_yuan:yuan(fields.voi_budget_yuan),rates,planning:{...plan,
            planning_requirements:requirementsData,planning_region:fields.planning_region.value || null,
            road_class:fields.road_class.value,maintain_current:maintain.checked,decay_model:fields.decay_model.value,
            allow_network_estimates:estimates.checked,scenarios,
            effects:creating ? plan.effects || {} : Object.fromEntries([...effectFields].map(([k,x])=>[k,x.read()]).filter(([,x])=>x)),
            total_yuan:yuan(fields.total_yuan),annual_yuan:annual.map((_,i)=>yuan(fields["cap_"+i])),
            metric:fields.metric.value,cutoff:read(fields.cutoff),target_percent:read(fields.target_percent),
            mqi_same_unit:confirm.checked,cost_basis:fields.cost_basis.value,method_limits:limits,
            strategy:fields.strategy.value,discount_rate:read(fields.discount)/100,retention_percent:read(fields.retention),
            enforce_targets:requireAll.checked,carbon_cap_t:read(fields.carbon_cap),use_published_carbon:useLiterature.checked,
            impacts:factors,repair,preventive:matrix.collect()}};
        form.inert=true;
        if (creating) { book.parameters=parameters; done(); }
        else {
          const meta=await api(byProject(s.meta.project_id,"parameters"),{parameters,expected_version:result.expected_version});
          if (ui.state()!==s) return;
          ui.update(s,meta);
        }
        $("drawer").close();
        if (!creating) {
          toast("已保存本项目参数。历史版本保持原值。");
          if (!$("science").hidden) await openTab(s.tab);
        }
      } catch(e) {error.textContent=e.message;error.hidden=false;}
      finally {form.inert=false;}
    };
    drawer(creating ? "新项目参数" : "参数与预算 · "+ui.projectName(s.meta),form);
    const focused=(supplements.get(treatmentId) || prices.get(treatmentId))?.block;
    if (focused) {
      focused.open=true;
      const effects=effectFields.get(treatmentId)?.block;
      if (effects) effects.open=true;
      focused.scrollIntoView({block:"start"});
      focused.querySelector("summary").focus({preventScroll:true});
    }
  }

  function rates(data) {
    if (!data) return null;
    const rows=Object.entries(data).filter(([,v])=>v.confirmed && v.good.evaluated_m);
    if (!rows.length) return null;
    return el("div","quality-rates",table(["原表指标","优良路率 ≥80","优等路率 ≥90","优良 / 有效评定公里","长度覆盖率"],rows.map(([k,x])=>[
      k,pct(x.good.percent),pct(x.excellent.percent),number(x.good.passed_m/1000,3)+" / "+number(x.good.evaluated_m/1000,3),pct(x.good.coverage_percent)])),
      note("按原表评定单元长度计，未提供车道时按方向和桩号区间分析。单元公里合计不等于路线净里程。","fine"));
  }

  function tradeoffs(summary,rerun) {
    const chosen=summary.alternatives.find(x=>x.strategy===summary.strategy);
    const body=el("div","library-comparison");
    if (summary.alternatives.length) {
      body.append(table(["方案","拟支出","费用现值","达标缺口¹","均值缺口²","改善量²","每万元改善²","吨 CO₂e","净收益现值³","交通服务改善⁴","其中重车⁴",""],summary.alternatives.map(x=>{
        const active=x.strategy===summary.strategy;
        const title=active ? tag(x.name,"verified") : x.name;
        return [title,funds(x.spend_yuan),funds(x.pv_yuan),number(x.shortfall_km_year,2),number(x.mean_gap_score_km_year,2),number(x.score_km_year,2),
          number(x.improvement_per_wan,3),number(x.carbon_t,3),funds(x.net_benefit_yuan),
          number(x.service),number(x.heavy_service),
          !x.available ? tag("条件不足","warn") : active ? "当前方案" : rerun ? button("查看明细",()=>rerun(x.strategy),"link") : "已存摘要"];
      })),note("¹ 各组逐年距目标还差的公里数之和。² 均值缺口与改善量按分·公里·年累计，单位资金采用费用现值。³ 通行成本节约扣除施工干扰和养护支出。⁴ 用年度车流量加权的指标改善量，单位为分·车公里，重车已包含在总量内。","fine"));
      const lower=summary.minimum_closed_km_year;
      body.append(note("费用、低碳和净收益方案共用下限，至少弥补 "+number(lower,3)+" 公里年，改善量不少于 "+number(summary.minimum_improvement,3)+" 分·公里·年。","fine"));
      if (chosen?.available) {
        const known=summary.alternatives.filter(x=>x.available && x.carbon_t!=null && x.sections>0);
        if (known.length>1) {
          const a=known.reduce((a,b)=>a.carbon_t<b.carbon_t ? a : b);
          const b=known.reduce((a,b)=>a.carbon_t>b.carbon_t ? a : b);
          if (b.carbon_t-a.carbon_t>1e-6) body.append(note(a.name+"比"+b.name+"少排 "+number(b.carbon_t-a.carbon_t,3)+" 吨 CO₂e，费用现值差 "+wan(a.pv_yuan-b.pv_yuan)+"，请同时核对改善量。"));
        }
      }
    }
    if (summary.comparison && !summary.comparison.flow_units) body.append(note("没有带年份且口径有效的日均交通量，暂无法量化交通服务改善。","fine"));
    for (const row of summary.alternatives) if (!row.available && row.reason) body.append(note(row.name+" · "+row.reason,"fine"));
    for (const [k,names] of Object.entries(summary.missing_factors || {})) {
      if (names.length) body.append(note((k==="carbon_t"?"缺碳因子":"缺用户成本参数")+" · "+names.join("、"),"fine"));
    }
    if (summary.alternatives.some(x=>!x.available)) body.append(note("条件不足表示可比参数缺失，或有参数的工法无法达到共同改善下限。未以其他方案替换。","diagnostic"));
    return body;
  }

  function targetsTable(d) {
    const hasPlan=d.selected_available;
    const rows=d.assessments.map(x=>[x.year,x.group,"≥ "+x.cutoff,pct(x.target_percent),pct(x.baseline_percent),
      hasPlan ? pct(x.percent) : "—",x.gap_pp==null ? "—" : x.gap_pp>.00001 ? tag(number(x.gap_pp,2)+" 个百分点","warn") :
      tag(x.evaluated_units===x.units ? "已达标" : "覆盖内达标",x.evaluated_units===x.units?"verified":"warn"),
      number(x.target_mean,2),number(x.baseline_mean,2),hasPlan?number(x.mean,2):"—",number(x.mean_gap,2),
      number(x.passed_m/1000,3)+" / "+number(x.evaluated_m/1000,3),pct(x.coverage_percent),
      x.standard_cutoff==null?"—":"≥ "+x.standard_cutoff+" · "+pct(x.standard_percent)+" / "+pct(x.standard_target)]);
    const basis=hasPlan ? "方案" : "基线";
    const rules=d.assessments.filter(x=>x.year===d.origin+1);
    const pair=(p,m)=>pct(p)+" / "+number(m,2);
    return el("div","quality-targets",
      d.comparison && disclosure("目标取值依据 · 各组路率和均值",
        note("从行业标准和已录入的规划要求取高。没有对应规划路率时参考附录 A。默认按同一分界保持当前水平。","fine"),
        table(["道路分组","行业标准","文件下限合并后","附录 A 路率","当前实测","采用目标","规划或管理文件"],rules.map(x=>[
          x.group,pair(x.standard_target,x.standard_mean),pair(x.minimum_percent,x.minimum_mean),
          x.appendix_table?"表 "+x.appendix_table+" · "+pct(x.appendix_percent)+(x.appendix_used?" · 采用":""):"—",
          pair(x.current_percent,x.current_mean),pair(x.target_percent,x.target_mean),x.requirements.map(r=>r.source).join("、") || "未录入"]))),
      table(["年份","道路分组","分界","目标比例","不新增养护","方案情景",basis+"路率差距","目标均值","基线均值","方案均值",basis+"均值差距",basis+"达标 / 有效公里","覆盖率","规范分界 · "+basis+" / 目标"],rows));
  }

  async function tab(s,version) {
    const p=s.meta.parameters;
    if (!p) throw new Error("请先选择已导入的地区项目。");
    const saved=await api(projectURL("libraries"));
    if (version!==ui.revision()) return;
    const selections=s.libraryChoice || {};
    const horizon=select("library-horizon","规划期",[["1","年度项目库"],["5","五年规划项目库"]],selections.horizon || 5);
    const route=select("library-route","范围",[["","全项目"],...currentRoutes(s.meta).map(k=>[k,k+" · "+ui.routeName(k)])],selections.route_id||"");
    const metric=select("library-metric","评价指标",metricChoices,selections.metric || p.planning.metric);
    const strategy=select("library-strategy","方案偏好",strategies,selections.strategy || p.planning.strategy);
    const model=select("library-model","衰减模型",decayModels,selections.decay_model || s.decayModel || p.planning.decay_model);
    const result=el("div","library-results"), tip=el("div"), savedList=el("div");
    const editor=button("项目参数与预算",()=>edit(s),"","filter");
    const generate=button("生成预览",()=>run(),"primary","stack");
    const override=amount("preview-total","本次试算总额 / 万元",selections.investment_yuan,.000001);
    override.lastChild.placeholder="沿用项目参数";
    const property=el("div","library-options",horizon,route,metric,model,strategy,override);
    const error=el("div","error");error.hidden=true;
    const autonomous=button("自主决策",()=>{if (override.lastChild.reportValidity()) ui.review.setup(request());},"","spark");
    const top=panel("stack","养护项目库",property,tip,el("div","library-actions",editor,autonomous,generate),error,savedList);
    $("bench").replaceChildren(top,result);
    function updateTip() {
      const five=horizon.lastChild.value==="5", origin=s.meta.years.at(-1);
      const plan=p.planning;
      const text = five ? "五年总额 "+wan(plan.total_yuan)+" · 已设 "+plan.annual_yuan.filter(v=>v!=null).length+" 个年度上限" : "年度预算 "+wan(p.budget_yuan);
      const year=five ? (origin+1)+"–"+(origin+5) : origin+1;
      tip.replaceChildren(el("div","tagline",tag(year+" 年","mode"),tag(text),
        tag("折现率 "+pct(100*plan.discount_rate)),tag(plan.carbon_cap_t==null?"未限碳":"排放上限 "+number(plan.carbon_cap_t,3)+" 吨")));
      if (override.lastChild.value) tip.append(note("本次总额 "+wan(yuan(override.lastChild))+"，只影响这次预览。"+(five?"仍遵守已设置的逐年上限。":""),"fine"));
      if (s.meta.input_coverage.pricing<s.meta.unit_count) tip.append(note("具备初筛字段 "+number(s.meta.input_coverage.ranking)+" 个单元。"+
        (plan.allow_network_estimates?"缺车道时保留原表区间，结构待核或采用项目宽度的单元按网级估算。":"当前仅试排已有结构类别和原表计量依据的单元。")+
        "每个单元须在同一年有至少两项可计价的技术方案。","fine"));
    }
    function list() {
      const entries=saved.libraries.map(x=>[x.id,new Date(x.created_at).toLocaleString("zh-CN")+" · "+
        (x.horizon===5?"五年":"年度")+" · "+(x.route_id || "全项目")+" · "+x.metric+" · "+modelName(x.decay_model)+" · "+strategyName(x.strategy)+" · "+wan(x.spend_yuan)]);
      if (!entries.length) return;
      const versions=select("library-saved","已保存版本",[["","选择已有项目库"],...entries],s.libraryPage?.summary.id || "",id=>{
        if (id) action(()=>api(projectURL("libraries/"+id)));
      });
      savedList.replaceChildren(versions);
    }
    function request() {
      return {expected_version:s.meta.parameter_version,route_id:route.lastChild.value || null,investment_yuan:yuan(override.lastChild),
        horizon:+horizon.lastChild.value,metric:metric.lastChild.value,decay_model:model.lastChild.value,strategy:strategy.lastChild.value};
    }
    let serial=0;
    async function action(load,description="正在读取项目库…",scroll=true) {
      const seq=++serial;
      top.inert=result.inert=true;
      error.hidden=true;
      const waiting=loading(description);top.append(waiting);
      try {
        const page=await load();
        if (version!==ui.revision() || seq!==serial) return;
        s.libraryPage=page;
        render(page);list();
        if (scroll) result.scrollIntoView({block:"start"});
      } catch(e) {
        if (version===ui.revision()) {error.textContent=e.message;error.hidden=false;error.scrollIntoView({block:"nearest"});}
      } finally {waiting.remove(); if (seq===serial) top.inert=result.inert=false;}
    }
    function run(preference) {
      if (preference) strategy.lastChild.value=preference;
      if (!override.lastChild.reportValidity()) return;
      s.libraryChoice=request();
      s.libraryFilters={};
      return action(()=>api(projectURL("libraries/preview"),s.libraryChoice),"正在检查入库窗口、连续施工条件和多目标资金方案…");
    }
    function render(page) {
      const d=page.summary, preview=d.id.startsWith("draft_"), stale=d.parameter_version!==s.meta.parameter_version;
      const canSelect=preview && !stale;
      const filters=s.libraryFilters || {};
      const inspect=button("参数快照",()=>drawer("该版项目参数",...[details("计价与规划参数",d.parameters),
        d.ancillary_per_m2 && details("附属费和预处理费（元/㎡）",{...d.ancillary_per_m2,...d.pretreatments_per_m2}),
        d.support?.component_fits?.length>0 && details("分项衰减标定",d.support.component_fits),details("标准锚点",d.references)].filter(Boolean)));
      const actions=el("div","library-actions",inspect,
        Object.assign(el("a","btn","导出完整 CSV"),{href:projectURL("libraries/"+d.id+"/download"),download:""}),
        canSelect && button("保存此版项目库",()=>action(async()=>{
          const next=await api(projectURL("libraries/"+d.id+"/save"),{});
          saved.libraries.unshift(next.summary);
          s.libraryFilters={};
          toast("已保存独立版本，后续调整不会覆盖本次结果。");return next;
        },"正在保存参数与项目明细…",false),"primary"));
      const overview=panel("stack",(preview?"预览 · ":"已保存 · ")+(d.route_id||"全项目")+" · "+d.years[0].year+
        (d.horizon===5?"–"+d.years.at(-1).year:"")+" · "+d.metric+" · "+modelName(d.decay_model)+" · "+strategyName(d.strategy),
        metrics([["首次需求",number(d.demand_count)+" 条"],["待核",number(d.counts["待核"]||0)+" 条"],
          ["拟安排",number(d.scheduled_sections)+" 段"],["资金占用",d.selected_available ? funds(d.spend_yuan) : "未试排"]]),
        note(d.solver_status,d.scheduled_sections ? "notice" : "diagnostic"),actions);
      if (d.candidate_id) {
        const c=d.candidate_constraints;
        overview.querySelector(".head").after(note(["自主决策 · "+d.candidate_id,
          c?.excluded_treatments?.length && "排除 "+c.excluded_treatments.join("、"),
          c?.hold_spending_of && "支出不超过 "+c.hold_spending_of,c?.priority==="expressway" && "高速公路优先",
          "上方“生成预览”会按普通试排重新计算。"].filter(Boolean).join("　"),"review-library-note"));
      }
      if (d.decision_review) {
        const r=d.decision_review;
        overview.querySelector(".head").after(note("自主决策建议 · "+r.diagnosis.summary+
          (r.hold_spending?"本轮以原支出封顶。":"")+(r.priority==="expressway"?"高速公路优先。":"")+
          "上方“生成预览”可重新运行普通试排。","review-library-note"));
      }
      if (d.comparison) {
        const c=d.comparison;
        overview.append(el("div","comparison-strip",
          el("b","","同年备选方案"),metrics([["至少两项技术备选",number(c.technical_pairs)+" 个单元"],
          ["至少两项可计价",number(c.paired_units)+" 个单元"],["仅一项可计价",number(c.single_units)+" 个单元"],
          ["可计价不足两类",number(c.shortfall_units)+" 个单元"]]),
          note("按同一单元、同一年度去重。拟安排中 "+number(c.estimated_funded)+" 个单元为网级估算。"+
            Object.entries(d.decision_units).map(([k,v])=>k+" "+number(v)).join(" · "),"fine"),
          d.algorithm==="network_search" && note("大规模路网采用连续施工窗口启发式搜索，结果为可行试算，未证明全局最优。","fine")));
        if (c.pending_categories) overview.append(note("待核构成　"+Object.entries(c.pending_categories)
          .map(([name,n])=>name+" "+number(n)).join(" · "),"fine"));
        if (c.preparation_review) overview.append(note("拟安排中 "+number(c.preparation_review)+
          " 个单元存在表 4.4.3 列明须预处理的病害。已计已知费用，局部工程量和其余费用待核。","fine"));
        if (c.supplement_priority?.length) overview.append(disclosure("哪些工法补齐参数后可增加第二类备选",
          note("只统计已有一类可计价方案、同年另有技术类别通过初筛的单元。各行可能涉及同一单元，不能相加。补齐后仍要核对施工长度、预处理和资金。","fine"),
          table(["待补工法","技术类别","对应单元"],c.supplement_priority.map(x=>[
            button(x.name,()=>drawer(x.name,ui.methods.evidence(d.method_evidence[x.id])),"link"),x.family,number(x.units)])),
          button("补录项目参数",()=>edit(s,null,null,3),"link","filter")));
      }
      if (stale) overview.append(note("本版使用此前参数，按原值显示。请重新生成以应用当前设置。","diagnostic"));
      for (const n of d.limitations || []) overview.append(note(n,"fine"));
      if (d.investment_yuan!=null) overview.append(note("此版使用单次试算总额 "+wan(d.investment_yuan)+"，项目默认预算未变。","fine"));
      overview.append(disclosure("统计口径与边界",d.notes.map(n=>note(n,"fine")),rates(d.observed),details("需求分类",d.categories)));
      const compare=tradeoffs(d,canSelect ? key=>{
        horizon.lastChild.value=d.horizon;route.lastChild.value=d.route_id||"";metric.lastChild.value=d.metric;
        model.lastChild.value=d.decay_model || "markov";override.lastChild.value=money(d.investment_yuan);updateTip();return run(key);
      }:null);
      const annualFunds=table(["年份","可用上限¹","新增需求","当年施工段","拟安排单元","养护支出","费用现值","吨 CO₂e","年末储备","年末待核"],
        d.years.map(y=>[y.year,wan(y.cap_yuan),number(y.new_demands),number(y.sections),number(y.funded_units),d.selected_available?wan(y.spend_yuan):"—",
          wan(y.pv_yuan),number(y.carbon_t,3),number(y.open_reserve),number(y.open_pending)]));
      const plan=panel("chart","逐年计划与目标缺口",annualFunds,
        note("¹ 已设总额时，未单设上限的年份共用该总额。年末储备含计划以后年度实施的项目，逐年结转。金额只计入实施年。","fine"),
        !d.selected_available && note("当前只列无新增养护基线，未获得可执行的预算情景。","diagnostic"),
        targetsTable(d),note("按原表评定长度计。覆盖率只针对已知长度，缺测不计为达标。","fine"));
      if (d.assessments.some(x=>x.gap_pp>0 || x.mean_gap>0)) plan.append(note("部分年份的路率或均值仍有缺口。请核对预算、未定价工法和待核项，再生成新版本。","diagnostic"));
      const rows=el("div");
      const years=select("library-year","当年施工及在库项目",[["","全部年份"],...d.years.map(y=>[y.year,y.year+" 年"])],filters.year || "");
      const status=select("library-status","按状态",[["","全部状态"],...["拟安排","储备","待核"].map(k=>[k,k])],filters.status || "");
      async function pageAt(offset) {
        const next={offset,year:years.lastChild.value,status:status.lastChild.value};
        await action(async()=>{
          const nextPage=await api(projectURL("libraries/"+d.id,next));
          s.libraryFilters=next;return nextPage;
        },"正在筛选项目明细…",false);
        if (version===ui.revision()) $("library-rows")?.scrollIntoView({block:"start"});
      }
      years.lastChild.onchange=status.lastChild.onchange=()=>pageAt(0);
      const previous=button("上一页",()=>pageAt(Math.max(0,page.offset-50)));
      const next=button("下一页",()=>pageAt(page.offset+50));
      previous.disabled=!page.offset;next.disabled=page.offset+page.rows.length>=page.count;
      const rowStatus=r=>r.scheduled_year ? "储备 · 拟于 "+r.scheduled_year+" 年实施" : r.status;
      const showRow=r=>drawer("项目明细 · "+r.route_id+" "+extent(r),
        el("div","tagline",tag(rowStatus(r)),tag(r.category),r.decision_unit && tag(r.decision_unit),r.estimate_level && tag(r.estimate_level),
          tag(r.area_source || (r.area_estimated?"按项目宽度估算":"原表工程量或待补"))),
        ui.methods.snapshot(s,d,r),
        note(r.trigger),table(["项目","本版值"],[["需求年 / 依据年",r.demand_year+" / "+r.basis_year],["原表",r.source_locator],
          ["单元",r.segment_id],["方向 / 车道",[r.direction_code||"待核",r.lane_code||"未提供（路段级）"].join(" / ")],
          ["结构类别",({subgrade:"路基",bridge:"桥梁",tunnel:"隧道"})[r.structure_category] || r.structure_category || "未知"],
          ["触发时 PCI",number(r.pci,2)],
          ["面积",number(r.area_m2,2)+" ㎡"],["估价工法",r.method],["估价适用年",r.estimate_year],["单元变动费",wan(r.estimate_yuan)],
          ["本行承担进场费",wan(r.setup_yuan)],["当年无新增养护 / 实施后",number(r.before,2)+" / "+number(r.after,2)],
          ["费用现值",wan(r.pv_yuan)],["吨 CO₂e",number(r.carbon_t,4)],["碳因子出处",r.carbon_source],
          ["通行节约扣干扰后现值",wan(r.user_saving_pv_yuan)],["净收益现值",wan(r.net_benefit_yuan)],["用户成本出处",r.user_source]]),
        r.pci_path && table(["年份","基线 PCI","无新增养护需求",d.metric+" 基线",d.metric+" 方案"],
          d.years.map((y,i)=>[y.year,number(r.pci_path[i],2),r.need_path[i],number(r.baseline_path[i],2),number(r.plan_path[i],2)])),
        r.pending?.length>0 && note("待核 · "+r.pending.join("、"),"diagnostic"),details("工法证据与原始定位",r));
      rows.append(el("div","library-actions",years,status,el("span","fine",number(page.count)+" 条 · 第 "+(page.offset/50+1)+" 页"),previous,next));
      if (d.priority_rule) rows.append(note(d.priority_rule,"fine"));
      if (page.rows.length) rows.append(table(["初筛优先级","年份","状态","路线 / 桩号","方向 · 车道","可计价 / 技术备选","需求类别","工法","面积 ㎡","拟支出","待核事项"],
        page.rows.map(r=>[r.priority_rank??"—",r.year,tag(rowStatus(r),r.status==="待核"?"warn":r.status==="拟安排"?"verified":"neutral"),
          button(r.route_id+" "+extent(r),()=>showRow(r),"link"),[r.direction_code,r.lane_code||"路段级"].filter(Boolean).join(" · "),
          r.comparable_count==null?"—":tag(r.comparable_count+" / "+r.technical_count,r.comparison_gap ? "warn":"verified"),
          r.category,r.method,number(r.area_m2,1)+(r.area_estimated?" *":""),r.scheduled_year?"—":wan(r.allocated_yuan),r.pending?.join("、")||"—"])));
      else rows.append(note("此范围没有项目记录。","fine"));
      const unitPanel=panel("route","项目明细",rows,note("列示拟实施年或首次需求年。筛选年度时，拟安排只计当年施工，以后年度的计划列入储备。点击路线与桩号查看逐年走势和原表位置。* 表示按项目宽度估算。","fine"));
      unitPanel.id="library-rows";
      result.replaceChildren(overview,...(compare.childElementCount?[panel("split","多目标方案比较",compare)]:[]),plan,unitPanel);
    }
    property.onchange=e=>{if(e.target===horizon.lastChild) override.lastChild.value="";updateTip();s.libraryChoice=request();};
    list();updateTip();
    if (s.libraryPage) render(s.libraryPage);
    else if (s.previewFromChat) {s.previewFromChat=false;await run();}
    else result.append(panel("route","从需求到实施年份",note("选择年度或五年规划，先生成预览。符合触发条件但资料不足的路段进入待核清单，满足试排条件的项目按资金和目标安排年份。确认后可保存独立版本。","fine")));
  }
  return {edit,tab,rates};
}
