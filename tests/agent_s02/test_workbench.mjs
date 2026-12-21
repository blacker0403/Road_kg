// Browser consumer tests. All network traffic is intercepted, including static files.
import { test, before, after } from "node:test";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import assert from "node:assert/strict";
const { chromium } = createRequire(import.meta.url)("playwright");
const origin = "http://127.0.0.1:8786";
let browser;
before(async () => { browser = await chromium.launch({headless:true}); });
after(async () => { await browser?.close(); });

const projects = ["west","east"].map((id,i) => ({
  id, name:i ? "青岚高速东段" : "青岚高速西段", route:"青岚高速",
  version:"V1", as_of_year:2026, years:[2024,2025],
  units:Array.from({length:12},(_,j) => ({
    id:(j<6?"up-":"down-")+(j%6+12), direction:j<6?"上行":"下行",
    station:`K${j%6+12}–K${j%6+13}`,lane:"1 车道",
  })),
}));
function mockRun(project, request, id) {
  const {year,unit_id,question,intent} = request;
  const answer = intent==="forecast" ? (project.id==="west" ? "仅有评估，尚未生成五年预测表。" : "未找到预测记录。")
    : intent==="assessment" ? "现有评估覆盖 12 段。" : project.id==="west" ? "查询结果为 94.1 分。" : "查询结果为 81.2 分。";
  const run = {project_id:project.id,version:project.version,run_id:id,question,year,unit_id,
    session_id:"session-"+project.id,task_id:id+"-task",turn_id:id+"-turn",revision:1,
    status:"completed",created_at:"2026-12-21T01:01:00Z",task_status:"verified",turn_status:"answered",
    answer,artifact_id:intent==="forecast"?null:"artifact-"+id,requests:0,seq:2};
  const rows = project.units.filter(u=>unit_id==="all" || u.id===unit_id).map((u,j)=>({
    ...u,unit_id:u.id,value:j===2?null:j===1?0:project.id==="west"?94.1:81.2,
    source_id:id+"-"+u.id,state:j===2?"missing":"observed",reason:j===2?"原表空白":"",
  }));
  const source = {file:"西段检测<表>.csv",sheet:"年度评定",row:4,column:"F",cell:"F4",raw_value:"94.10",
    unit_id:rows[0].unit_id,year,direction:rows[0].direction,station:rows[0].station,lane:rows[0].lane,
    transform:"保留原值",source_id:rows[0].source_id,sha256:"7".repeat(64)};
  const assessment = intent==="assessment";
  const artifact = !run.artifact_id ? null : {
    id:run.artifact_id,kind:assessment?"assessment":"fact",project_id:project.id,version:project.version,
    title:assessment?"资料评估":"检测明细",run_id:id,verified:true,
    payload:assessment?{summary:"年度资料完整度核验"}:
      {metric:"PCI",year,unit_id,unit:"分",total:rows.length,valid:rows.filter(r=>r.value!=null).length,
        mean:rows.length===1 ? rows[0].value : 85.5,rows},
  };
  const events = ["绑定查询范围","核验原表位置"].map((title,i)=>({
    seq:i+1,step_id:"s"+i,actor:i?"独立核验":"主 Agent",title,note:project.name+" "+id,
    state:"done",at:"2026-12-21T01:01:00Z",tool:i?"B4":"B1",refs:[],
  }));
  return {run,events,artifact,source:intent==="trace"?source:null,raw:source};
}
const act = (p,key) => p.locator(`[data-action="${key}"]:visible`).first();
const click = (p,key) => act(p,key).click();
const has = async (p,sel,s) => p.locator(sel).filter({hasText:s}).first().waitFor();
const text = (p,sel) => p.locator(sel).first().innerText();
const apiMatch = /^\/api\/s02(\/.*)$/;
async function setup(t,width=1440) {
  const p = await browser.newPage({viewport:{width,height:width<500?820:900},hasTouch:width<500,
    isMobile:width<500,locale:"zh-CN",reducedMotion:"reduce",serviceWorkers:"block"});
  p.setDefaultTimeout(3000);
  const state = {runs:[], submissions:[], requests:[], controls:[], errors:[], token:"test-only-scope",
    onGet:null,onCreate:null,onControl:null,onSource:null,onHistory:null,onArtifact:null};
  t.after(async()=>{await p.close();assert.deepEqual(state.errors,[]);});
  p.on("pageerror",e=>state.errors.push(e.message));
  await p.route("**/*",async route=>{
    const req=route.request(), url=new URL(req.url()), path=url.pathname;
    const fail = reason=>{state.errors.push(reason);return route.abort();};
    const respond = (json,status=200)=>route.fulfill({status,json});
    if(url.origin!==origin) return fail("外部请求");
    if(path.startsWith("/agent_s02/")) {
      const name=path.slice(11)||"index.html";
      if(!/^[a-z][a-z0-9_-]*\.(js|css|html)$/.test(name)) return fail(path);
      const file=new URL("../../app/agent_s02/"+name,import.meta.url);
      const body=await readFile(file,"utf8").catch(()=>"");
      const contentType=({"css":"text/css","html":"text/html","js":"application/javascript"})[name.split(".").pop()]+"; charset=utf-8";
      return route.fulfill({body,contentType,status:body?200:404});
    }
    const key=path.match(apiMatch)?.[1];
    if(key==="/bootstrap") return respond({projects,token:state.token,mode:"offline",version:"S02"});
    if(req.headers()["x-s02-token"]!==state.token) return fail("缺少认证");
    const body=req.postDataJSON(), projectId=body?.project_id || url.searchParams.get("project_id");
    const project=projects.find(x=>x.id===projectId);
    if(!project) return fail("缺少项目绑定 "+path);
    state.requests.push({url,body});
    if(key==="/history" && await state.onHistory?.({route,respond,project})) return;
    if(key==="/history") return respond({runs:state.runs.map(r=>r.run).filter(r=>r.project_id===projectId)});
    if(key==="/runs") {
      state.submissions.push(body);
      const dup=state.runs.find(r=>r.request===body.request_id);
      const item=dup || mockRun(project,body,"r"+(state.runs.length+1));
      if (!dup) {
        item.request=body.request_id;
        state.runs.unshift(item);
      }
      if(await state.onCreate?.({route,body,item,respond})) return;
      return respond({run_id:item.run.run_id,created:!dup});
    }
    const [,group,id,action,arg]=key?.split("/")??[];
    const item=state.runs.find(x=>x.run.project_id===projectId &&
      (group==="runs"?x.run.run_id===id:x.artifact?.id===id));
    if(!item) return fail("读取了无效记录 "+path);
    if(group==="artifacts" && action==="sources") {
      if(await state.onSource?.({route,respond,item})) return;
      return respond({source:{...item.raw,source_id:arg}});
    }
    if(group==="artifacts") {
      if(await state.onArtifact?.({item,route,respond})) return;
      const copy=structuredClone(item.artifact), payload=copy.payload;
      const dir=url.searchParams.get("direction"), sort=url.searchParams.get("sort");
      const page=Number(url.searchParams.get("page")),size=Number(url.searchParams.get("size"));
      if(dir && dir!=="全部") payload.rows=payload.rows.filter(r=>r.direction===dir);
      if(sort==="asc" || sort==="desc") payload.rows.sort((a,b)=>
        a.value===null ? 1 : b.value===null ? -1 : (a.value-b.value)*(sort==="asc"?1:-1));
      const matched=payload.rows.length;
      payload.rows=payload.rows.slice((page-1)*size,page*size);
      return respond({artifact:copy,matched,page,size});
    }
    if(action) {
      state.controls.push(action);
      if(await state.onControl?.({item,action,respond})) return;
      item.run.status=({pause:"paused",resume:"running",cancel:"cancelled"})[action];
      return respond({status:item.run.status});
    }
    const after=Number(url.searchParams.get("after"));
    if(await state.onGet?.({item,after,respond,route})) return;
    const {run,artifact,events,source}=item;
    return respond({run,artifact,events:events.filter(e=>e.seq>after),source});
  });
  await p.goto(origin+"/agent_s02/");
  const loaded = await p.locator("#question").count() || await p.locator("#question").waitFor({state:"attached",timeout:900}).then(()=>1).catch(()=>0);
  assert.equal(loaded,1,"工作台应提供受控的对话入口");
  await p.locator("#question:enabled").waitFor();
  return {p,state};
}
async function send(p,prompt) {
  await p.fill("#question",prompt);
  await p.click("#send");
}
async function capture(p,name) {
  if(process.env.S02_UI_SHOTS) await p.screenshot({path:process.env.S02_UI_SHOTS+"/"+name+".png"});
}
async function fits(p) {
  assert.deepEqual(await p.evaluate(()=>[...document.querySelectorAll("html,body,main,#rail,#thread,#inspector,#composer,.modal-body")]
    .filter(e=>e.clientWidth && e.scrollWidth>e.clientWidth+1).map(e=>e.id || e.nodeName)),[]);
}
test("新项目不显示伪答复。查询与追溯使用同一份事实，原值不丢精度",async t=>{
  const {p,state}=await setup(t);
  assert.equal(state.submissions.length,0);
  assert.equal(await p.locator("#timeline li").count(),0);
  await capture(p,"start");
  await send(p,"这段去年的 PCI 是多少？原表在哪？刚才做过哪些操作？");
  await has(p,"#answer","94.1");
  const first=state.submissions[0];
  assert.equal(first.intent,"ask");assert.equal(first.project_id,"west");
  assert.equal(first.unit_id,"up-12");assert.equal(first.year,2025);
  assert.ok(first.request_id.length>=20);
  await has(p,"#timeline","核验原表位置");
  await capture(p,"fact");
  await click(p,"source");
  await has(p,"dialog[open]","西段检测<表>.csv");
  await has(p,"dialog[open]","94.10");
  await has(p,"dialog[open]","F4");
  await p.keyboard.press("Escape");
  assert.equal(await p.evaluate(()=>document.activeElement.dataset.action),"source");
  assert.equal(state.submissions.length,1);
  await click(p,"open");
  await has(p,"[data-run=r2]","查看");
  assert.equal(state.submissions[1].reference_run_id,"r1");
  assert.equal(state.submissions[1].artifact_id,"artifact-r1");
  await p.reload();
  await has(p,"#answer","94.1");
  assert.equal(state.submissions.length,2);
});
test("有评估未生成预测和没有记录区分展示，跨项目不串用",async t=>{
  const {p,state}=await setup(t);
  await click(p,"assessment");
  await has(p,"#thread","年度资料完整度核验");
  await click(p,"forecast");
  await has(p,"#answer","仅有评估");
  await p.selectOption("#project","east");
  await click(p,"forecast");
  await has(p,"#answer","未找到预测记录");
  assert.equal(state.submissions[2].reference_run_id,undefined);
  assert.doesNotMatch(await text(p,"#thread"),/年度资料完整度|西段/);
  assert.equal(await p.locator("[data-run=r1]").count(),0);
});
test("明细支持零值、缺项、双方向、排序和分页，拒绝未核验的成果",async t=>{
  const {p,state}=await setup(t);
  await p.selectOption("#unit","all");
  await click(p,"fact");
  await has(p,"#answer","94.1");
  await has(p,"#thread","原表空白");
  assert.match(await text(p,"#thread"),/\b0(?:\.0)?\s*分|\s0(?:\.0)?\s/);
  await capture(p,"all");
  await click(p,"next");
  await has(p,"#thread","下行 K17");
  await p.selectOption("#direction","上行");
  await p.selectOption("#sort","asc");
  await has(p,"#thread tbody tr:first-child","K13");
  assert.doesNotMatch(await text(p,"#thread tbody"),/下行/);
  assert.equal(state.submissions.length,1);
  state.onCreate=async({item})=>{item.artifact.verified=false;};
  await send(p,"再读一次");
  await has(p,"#thread","核验");
  assert.equal(await p.locator("#thread tbody").count(),0);
});

test("响应丢失重试沿用请求号，事件跳号从零补齐，同一步只显示最终回执",async t=>{
  const {p,state}=await setup(t);
  let missed=false, count=0;
  const cursors=[];
  state.onCreate=async({route})=>{
    if(missed) return;
    missed=true;
    await route.abort("failed");
    return true;
  };
  state.onGet=async({item,after,respond})=>{
    const {run,events,artifact}=item;
    const e2={...events[0],seq:2,state:"done",title:"已核对范围"};
    const e3={...events[1],seq:3};
    cursors.push(after);
    count++;
    if (count===1) await respond({run:{...run,status:"running",seq:1,answer:"",artifact_id:null},
      events:[{...events[0],state:"running"}],artifact:null,source:null});
    else if (count===2) await respond({run:{...run,seq:3},events:[e3],artifact,source:null});
    else await respond({run:{...run,seq:3},events:[events[0],e2,e3],artifact,source:null});
    return true;
  };
  await click(p,"fact");
  await has(p,"#timeline","已核对范围");
  assert.deepEqual(cursors.slice(0,3),[0,1,0]);
  assert.equal(await p.locator("#timeline li").count(),2);
  assert.equal(state.runs.length,1);
  assert.equal(state.submissions.length,2);
  assert.deepEqual(state.submissions[0],state.submissions[1]);
});
test("暂停和取消等待执行回执，历史回看锁定，当前结果不覆盖旧轮",async t=>{
  const {p,state}=await setup(t);
  await click(p,"assessment");
  await has(p,"#answer","现有评估");
  state.onCreate=async({item})=>{
    item.run.status="running";item.run.answer="";item.artifact=null;item.run.artifact_id=null;
  };
  state.onControl=async({item,action,respond})=>{
    if(action!=="cancel") return;
    item.run.status="cancel_requested";await respond({status:"cancel_requested"});return true;
  };
  await click(p,"fact");
  await click(p,"pause");await click(p,"resume");await click(p,"cancel");
  await has(p,"#thread",/取消中|已请求取消/);
  assert.doesNotMatch(await text(p,"#thread"),/已取消/);
  await p.locator("[data-run=r1]:visible").first().click();
  await has(p,"#answer","现有评估");
  state.runs[0].run.status="cancelled";
  state.runs[0].run.answer="已取消此次查询。";
  await has(p,"#rail [data-run=r2]","已取消");
  await has(p,"#answer","现有评估");
  await click(p,"latest");
  await has(p,"#thread","已取消");
  assert.deepEqual(state.controls,["pause","resume","cancel"]);
});
test("旧项目迟到结果和恶意文本不影响当前项目",async t=>{
  const {p,state}=await setup(t);
  let release,arrived;
  const entered=new Promise(resolve=>arrived=resolve);
  const blocker=new Promise(resolve=>release=resolve);
  state.onGet=async({item})=>{
    if(item.run.project_id==="west"){arrived();await blocker;}
  };
  await send(p,"<img src=x onerror='window.injected=true'> 为什么");
  await entered;
  await p.selectOption("#project","east");
  await click(p,"fact");
  await has(p,"#answer","81.2");
  release();
  await p.waitForLoadState("networkidle");
  await has(p,"#answer","81.2");
  await p.selectOption("#project","west");
  await has(p,"#answer","94.1");
  assert.equal(await p.evaluate(()=>window.injected),undefined);
  assert.equal(await p.locator("img").count(),0);
});
for(const width of [1366,1024,820,390,320]) test("读取及回看布局 "+width,async t=>{
  const {p}=await setup(t,width);
  await fits(p); await capture(p,"empty-"+width);
  await click(p,"fact");
  await has(p,"#answer","94.1");
  await fits(p); await capture(p,"result-"+width);
  if(width<=850) {
    await click(p,"details");
    await has(p,"dialog[open]","核验原表位置");
    await fits(p); await capture(p,"drawer-"+width);
    await p.keyboard.press("Escape");
    assert.equal(await p.evaluate(()=>document.activeElement.dataset.action),"details");
  }
  await click(p,"source");
  await has(p,"dialog[open]","F4");await fits(p);
  await p.keyboard.press("Escape");
  await p.selectOption("#unit","all");await click(p,"fact");
  await has(p,"#thread","原表空白");
  await fits(p);await capture(p,"list-"+width);
  if(width<=1100) await click(p,"nav");
  await p.locator("[data-run=r1]:visible").first().click();
  await act(p,"latest").waitFor();
  await fits(p);
  await click(p,"latest");
  await has(p,"#thread","原表空白");
});


test("只读档案正文只出现一次。直接点开历史原行不会隐式发起新轮次",async t=>{
  const {p,state}=await setup(t);
  state.onCreate=async({item,body})=>{
    if(body.intent==="assessment") item.run.answer=item.artifact.payload.summary;
  };
  await click(p,"assessment");
  await has(p,"#answer","年度资料完整度核验");
  assert.equal((await text(p,"#thread")).split("年度资料完整度核验").length,2);
  await click(p,"fact");
  await has(p,"#answer","94.1");
  await click(p,"source");await click(p,"trace");
  await has(p,"#thread","94.10");
  const body=state.submissions[2];
  assert.equal(body.intent,"trace");
  assert.equal(body.reference_run_id,"r2");
  assert.equal(body.artifact_id,"artifact-r2");
  assert.equal(body.source_id,"r2-up-12");
  await p.locator("[data-run=r2]").click();
  await click(p,"source");await has(p,"dialog[open]","94.10");
  assert.equal(await act(p,"trace").count(),0);
  await p.keyboard.press("Escape");
  assert.equal(state.submissions.length,3);
});
test("主 Agent 晚于首个事件确定范围，后续追问沿用最终方向和年份",async t=>{
  const {p,state}=await setup(t);
  let initial=true;
  state.onGet=async({item,respond})=>{
    if (initial) {
      initial=false;
      await respond({run:{...item.run,status:"running",seq:1,answer:"",artifact_id:null},
        events:[item.events[0]],artifact:null,source:null});
      item.run.unit_id="down-13";item.run.year=2024;
      item.artifact.payload.year=2024;item.artifact.payload.unit_id="down-13";
      Object.assign(item.artifact.payload.rows[0],{unit_id:"down-13",direction:"下行",station:"K13–K14"});
      return true;
    }
  };
  await send(p,"查下行 K13–K14 的 2024 年 PCI");
  await has(p,"#answer","94.1");
  assert.equal(await p.inputValue("#unit"),"down-13");
  assert.equal(await p.inputValue("#year"),"2024");
  await send(p,"原表在哪？");
  await p.locator("[data-run=r2]").waitFor();
  assert.equal(state.submissions[1].reference_run_id,"r1");
  assert.equal(state.submissions[1].unit_id,"down-13");
  assert.equal(state.submissions[1].year,2024);
});
test("未通过来源核验的历史结果与缺失成果不得显示为已确认数值",async t=>{
  const {p,state}=await setup(t);
  state.onCreate=async({item})=>{item.artifact=null;};
  await click(p,"fact");
  await has(p,"#answer","核验");
  assert.equal(await p.locator("#timeline li,#inspector .asset").count(),0);
  assert.doesNotMatch(await text(p,"#thread"),/94.1/);
  assert.equal(await p.locator("#thread table").count(),0);
});
test("切换项目后相同资料版本也不能展示晚到的原始记录",async t=>{
  const {p,state}=await setup(t);
  let release,arrived;
  const entered=new Promise(resolve=>arrived=resolve);
  const gate=new Promise(resolve=>release=resolve);
  state.onSource=async()=>{arrived();await gate;};
  await click(p,"fact");await has(p,"#answer","94.1");
  await click(p,"source");await entered;
  await p.keyboard.press("Escape");
  await p.selectOption("#project","east");
  await click(p,"fact");await has(p,"#answer","81.2");
  release();
  await p.waitForLoadState("networkidle");
  assert.equal(await p.locator("dialog[open]").count(),0);
  assert.doesNotMatch(await text(p,"#thread"),/94.1|西段/);
});


test("同一运行多次暂停、恢复各留一项回执，手机无结果时仍标清项目",async t=>{
  const {p,state}=await setup(t,390);
  state.onCreate=async({item})=>{
    const base=item.events[0];
    item.events=[
      {...base,step_id:"pause",seq:1,title:"申请暂停",state:"running"},
      {...base,step_id:"pause",seq:2,title:"已暂停",state:"paused"},
      {...base,step_id:"resume-3",seq:3,title:"回执恢复",state:"done"},
      {...base,step_id:"pause",seq:4,title:"申请暂停",state:"running"},
      {...base,step_id:"pause",seq:5,title:"已暂停",state:"paused"},
      {...base,step_id:"resume-6",seq:6,title:"回执恢复",state:"done"},
      {...item.events[1],seq:7},
    ];
    item.run.seq=7;
    item.run.origin="fallback";
    item.run.requests=1;
  };
  await click(p,"forecast");
  await has(p,"#answer","仅有评估");
  assert.match(await text(p,"#thread"),/青岚高速西段/);
  await click(p,"details");
  assert.equal(await p.locator("#timeline li").count(),5);
  assert.equal(await p.locator("#timeline li").filter({hasText:"已暂停"}).count(),2);
  assert.doesNotMatch(await text(p,"#timeline"),/申请暂停/);
  await has(p,"#detail-body","本地接续");
});

test("暂停后追问步骤，可仅继续或取消所选的历史运行，当前轮回执不被覆盖",async t=>{
  const {p,state}=await setup(t);
  state.onCreate=async({item,body})=>{
    if(body.intent==="fact") {
      Object.assign(item.run,{status:"running",task_status:"running",turn_status:"pending",answer:"",artifact_id:null});
      item.artifact=null;
    } else if(body.intent==="steps") {
      Object.assign(item.run,{answer:"上一轮读取了已选范围。",artifact_id:null,tools:["F1"]});
      item.artifact=null;
    }
  };
  await click(p,"fact");
  await click(p,"pause");
  await has(p,"#thread","已暂停");
  await click(p,"steps");
  await has(p,"#answer","上一轮读取了已选范围");
  assert.equal(state.submissions[1].reference_run_id,"r1");
  await p.locator("[data-run=r1]").click();
  await has(p,"#thread","仅控制第 1 轮");
  await capture(p,"paused-history");
  assert.equal(await p.locator("#compose").isVisible(),false);
  await click(p,"resume");
  await has(p,"#thread","进行中");
  await click(p,"cancel");
  await has(p,"#thread","已取消");
  await click(p,"latest");
  await has(p,"#answer","上一轮读取了已选范围");
  const actions=state.requests.map(r=>r.url.pathname).filter(path=>/\/(pause|resume|cancel)$/.test(path));
  assert.deepEqual(actions,["/api/s02/runs/r1/pause","/api/s02/runs/r1/resume","/api/s02/runs/r1/cancel"]);
  assert.equal(await p.locator("[data-action=cancel]").count(),0);
});
for(const tools of [["B4"],["B4","F1"]]) test("纯追溯聚焦单个原值，保留完整成果和原选择范围 "+tools.join("+"),async t=>{
  const {p,state}=await setup(t);
  await p.selectOption("#unit","all");
  await click(p,"fact");
  await has(p,"#thread","原表空白");
  await p.selectOption("#unit","down-16");
  await p.selectOption("#year","2024");
  state.onCreate=async({item,body})=>{
    if(body.intent!=="trace") return;
    const prior=state.runs[1];
    item.source={...prior.raw,unit_id:"up-12"};
    item.artifact=prior.artifact;
    Object.assign(item.run,{tools,year:2025,unit_id:"all",focus_unit_id:"up-12",
      source_id:item.source.source_id,artifact_id:prior.artifact.id,answer:"原表在年度评定 F4。"});
  };
  await click(p,"source");
  await click(p,"trace");
  await has(p,"#thread","94.10");
  await has(p,"#thread .context","上行 K12–K13");
  assert.doesNotMatch(await text(p,"#thread"),/原表空白|下行 K17/);
  assert.equal(await p.inputValue("#unit"),"down-16");
  assert.equal(await p.inputValue("#year"),"2024");
  assert.equal(await p.locator("#thread table").count(),0);
  await capture(p,"trace-only");
  await click(p,"locate");
  await has(p,"#thread","原表空白");
  assert.equal(state.submissions.length,2);
  await click(p,"open");
  await p.locator("[data-run=r3]").waitFor();
  assert.equal(state.submissions[2].artifact_id,"artifact-r1");
  assert.equal(state.submissions[2].reference_run_id,"r2");
});
for(const endpoint of ["history","run","source","artifact"]) test("权限或版本失效时清掉旧回执 "+endpoint,async t=>{
  const {p,state}=await setup(t);
  await p.selectOption("#unit","all");
  await click(p,"fact");
  await has(p,"#answer","94.1");
  const deny=async({respond})=>{await respond({detail:"没有访问权限或版本已失效。"},endpoint==="artifact"?409:403);return true;};
  if (endpoint==="history") {state.onHistory=deny;await click(p,"refresh");}
  if (endpoint==="run") {state.onGet=deny;await p.locator("[data-run=r1]").click();}
  if (endpoint==="source") {state.onSource=deny;await click(p,"source");}
  if (endpoint==="artifact") {state.onArtifact=deny;await click(p,"next");}
  await has(p,"body","没有访问权限或版本已失效");
  assert.doesNotMatch(await text(p,"body"),/94.1|原表空白|核验原表位置/);
  assert.equal(await p.locator("#thread table,#inspector .asset").count(),0);
});


test("查询与追溯合并时，保留明细、依据和明确的受检范围",async t=>{
  const {p,state}=await setup(t,390);
  state.onCreate=async({item})=>{
    item.source=item.raw;
    Object.assign(item.run,{tools:["B1","B4","F1"],source_id:item.source.source_id,focus_unit_id:"up-12"});
  };
  await send(p,"查 PCI 并给我原行及步骤");
  await has(p,"#thread tbody","94.1");
  await has(p,"#thread .source-summary","94.10");
  await fits(p);
});
for(const mismatch of ["year","focus"]) test("拒绝与当前范围不符的成功回执 "+mismatch,async t=>{
  const {p,state}=await setup(t);
  state.onCreate=async({item})=>{
    if (mismatch==="year") item.artifact.payload.year=2024;
    else {
      item.source=item.raw;
      Object.assign(item.run,{tools:["B4"],focus_unit_id:"down-16",source_id:item.source.source_id});
    }
  };
  await click(p,"fact");
  await has(p,"#answer","核验");
  assert.doesNotMatch(await text(p,"body"),/94\.1|核验原表位置/);
  assert.equal(await p.locator("#thread table,#inspector .asset").count(),0);
});
test("撤权后迟到的提交响应不能恢复旧项目的成果和历史",async t=>{
  const {p,state}=await setup(t);
  await click(p,"fact");
  await has(p,"#answer","94.1");
  let release,arrived;
  const entered=new Promise(resolve=>arrived=resolve);
  const gate=new Promise(resolve=>release=resolve);
  state.onCreate=async()=>{arrived();await gate;};
  state.onSource=async({respond})=>{await respond({detail:"项目已停用"},403);return true;};
  await send(p,"再查一次");
  await entered;
  await click(p,"source");
  await has(p,"#notice","项目已停用");
  release();
  await p.waitForLoadState("networkidle");
  assert.equal(await p.locator("[data-run],#thread table,#inspector .asset").count(),0);
  assert.equal(await p.locator("#question").isDisabled(),true);
  assert.doesNotMatch(await text(p,"body"),/94\.1|核验原表位置/);
});


for(const [pause,resume,cancel] of [["先暂停。","继续！","不要继续了。"],["暂停","恢复","取消"]]) {
  test("独立控制命令只作用于眼前运行，不新增问答 "+pause+resume+cancel,async t=>{
    const {p,state}=await setup(t);
    state.onCreate=async({item})=>{
      Object.assign(item.run,{status:"running",task_status:"running",answer:"",artifact_id:null});
      item.artifact=null;
    };
    await click(p,"fact");
    await act(p,"pause").waitFor();
    await send(p,pause);
    await act(p,"resume").waitFor();
    await send(p,resume);
    await act(p,"pause").waitFor();
    await send(p,cancel);
    await has(p,"#thread","已取消");
    assert.equal(await p.inputValue("#question"),"");
    assert.deepEqual(state.controls,["pause","resume","cancel"]);
    assert.equal(state.submissions.length,1);
    assert.equal(await p.locator("[data-run]").count(),1);
    await click(p,"help");
    await has(p,"dialog[open]","先暂停");
  });
}
test("运行状态不符时不派发控制，含动词的正常问题仍按整句提交",async t=>{
  const {p,state}=await setup(t);
  state.onCreate=async({item,body})=>{
    if(body.intent==="fact") {
      Object.assign(item.run,{status:"running",task_status:"running",answer:"",artifact_id:null});
      item.artifact=null;
    }
  };
  await click(p,"fact");await act(p,"pause").waitFor();
  await send(p,"继续");
  await has(p,"#notice","当前状态");
  await send(p,"暂停");
  await act(p,"resume").waitFor();
  await send(p,"暂停！");
  await has(p,"#notice","当前状态");
  await send(p,"不要继续了这句话是取消命令吗？");
  await has(p,"#answer","94.1");
  await send(p,"取消。");
  await has(p,"#notice","没有正在执行");
  assert.deepEqual(state.controls,["pause"]);
  assert.deepEqual(state.submissions.map(b=>b.intent),["fact","ask"]);
  assert.equal(state.submissions[1].question,"不要继续了这句话是取消命令吗？");
  assert.equal(state.runs[1].run.status,"paused");
});
