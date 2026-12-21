// Run from this folder with node --test review.test.mjs and Playwright on NODE_PATH.
// A new offline context per case. No active workbench, project files or model connection.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";

const { chromium } = createRequire(import.meta.url)("playwright");
const url = process.env.S01_PAGE ? pathToFileURL(resolve(process.env.S01_PAGE)) : new URL("index.html", import.meta.url);
let chromiumBrowser;
before(async()=>{ chromiumBrowser=await chromium.launch({headless:true}); });
after(async()=>{ await chromiumBrowser?.close(); });
async function open(t, width=1440, height=900) {
  const p = await chromiumBrowser.newPage({
    offline:true,serviceWorkers:"block",locale:"zh-CN",reducedMotion:"reduce",
    viewport:{width,height},hasTouch:width<=480,isMobile:width<=480,
  });
  p.setDefaultTimeout(3000);
  const errors=[];
  p.on("pageerror",e=>errors.push(e.message));
  p.on("console",msg=>{if (msg.type()==="error") errors.push(msg.text());});
  p.on("request",req=>{
    const loc=new URL(req.url());
    if (loc.href===url.href) return;
    if (process.env.S01_PAGE || loc.protocol!=="file:" ||
        new URL(".",loc).href!==new URL(".",url).href || !/\.(css|js)$/.test(loc.pathname)) errors.push(loc.protocol);
  });
  t.after(async()=>{await p.close();assert.deepEqual(errors,[],"页面异常或非本地资源");});
  await p.goto(url.href);
  await p.locator("#chart > svg").waitFor();
  return p;
}
const action=(p,key,value,root="")=>p.locator(`${root} [data-action="${key}"]${value==null?"":`[data-value="${value}"]`}:visible`).first();
const hit=(p,...args)=>action(p,...args).click();
const textOf=(p,selector)=>p.locator(selector).innerText();
const expectText=async(p,selector,re)=>assert.match(await textOf(p,selector),re);
async function nav(p,type,key) {
  if (!await p.locator("#rail").isVisible()) await hit(p,"nav");
  await hit(p,type,key,p.viewportSize().width<=1100?"#drawer":"#rail");
}
async function close(p) {
  await p.keyboard.press("Escape");
  await p.locator("#modal").waitFor({state:"hidden"});
}
async function layout(p) {
  const failures = await p.evaluate(()=>[...document.querySelectorAll(
    "body,#shell,#main,#scroll,#thread,#composer,.card,#inspector,.detail-body,.modal-body,#drawer,.im-panel,.bd-list,.replay-box"
  )].filter(el=>el.clientWidth && el.scrollWidth>el.clientWidth+1).map(el=>[el.id||el.className,el.clientWidth,el.scrollWidth]));
  assert.deepEqual(failures,[],"只有宽表允许横向滚动");
}
async function shot(p,name){
  if (process.env.S01_SHOTS) await p.screenshot({path:resolve(process.env.S01_SHOTS,name+".png")});
}
async function tableAudit(p,expectedCount) {
  const rows = await p.locator("#thread .data-table tbody tr").evaluateAll(rows=>rows.map(r=>({
    name:r.cells[0].innerText.trim(), values:[...r.querySelectorAll("td.future")].map(td=>Number(td.innerText)),
    gap:r.querySelector(".reason")?.innerText || "",
  })));
  const names = ["上行","下行"].flatMap(d=>[12,13,14,15,16,17].map(k=>d+" K"+k+"–K"+(k+1)));
  assert.deepEqual(rows.map(r=>r.name).sort(),names.sort(),"按方向和桩号核对，不能用重复行凑够数量");
  const cells=rows.flatMap(r=>r.values);
  assert.equal(cells.length,expectedCount);
  assert.ok(cells.every(v=>v>0 && v<=100));
  for (const r of rows) {
    assert.equal(r.values.length,r.gap?0:5);
    if (r.gap) assert.match(r.gap,/未算/);
  }
  const missing=rows.filter(r=>r.gap).map(r=>r.name);
  assert.deepEqual(missing,expectedCount===50?["上行 K14–K15","下行 K16–K17"]:[]);
  return rows;
}
test("纯评估无曲线，追问全部仅展示资料核对，允许预览另一份记录",async t=>{
  const p=await open(t);
  await nav(p,"record","assessed");
  await expectText(p,".answer",/尚未生成五年预测表/);
  await expectText(p,"#inspector .idle",/未执行/);
  await hit(p,"ask","all");
  assert.equal(await p.locator(".assessment-list tbody tr").count(),12);
  assert.equal(await p.locator("#chart,.data-table,.unit-values").count(),0);
  await hit(p,"unit","10");
  await expectText(p,"#modal",/90.4（整幅）/);
  await expectText(p,"#modal",/未生成预测表/);
  await close(p);
  await hit(p,"record","partial","#thread");
  await expectText(p,".answer",/10 \/ 12/);
  assert.equal(await p.locator("#chart").count(),1);
});
test("部分、补齐、回看三次逐项核对，方向、基期和缺项不串用",async t=>{
  const p=await open(t);
  await shot(p,"desktop");
  await expectText(p,".answer",/92.4.*83.2/);
  await hit(p,"inspect",7);
  await expectText(p,".plot-tip",/2030.*上行 85.9.*下行 80.5/);
  await p.locator("#prompt").fill("所有路段");
  await p.locator("#prompt").press("Enter");
  const initial=await tableAudit(p,50);
  await expectText(p,"#inspector",/无新增预测|打开已有结果/);
  assert.equal(await p.locator(".timeline").getByText("五年衰减推演").count(),0);
  await nav(p,"record","complete");
  await hit(p,"ask","all");
  const newer=await tableAudit(p,60);
  assert.deepEqual(newer.filter((_,i)=>initial[i].values.length>0),initial.filter(r=>!r.gap));
  await nav(p,"record","partial");
  await hit(p,"ask","all");
  assert.deepEqual(await tableAudit(p,50),initial);
  await p.locator("#direction").selectOption("下行");
  assert.equal(await p.locator(".data-table tbody tr").count(),6);
  await expectText(p,".answer",/下行 6 段/);
  await hit(p,"ask","all");
  await tableAudit(p,50);
});
test("逐段原行、整幅误用防护、明细返回、筛选和降幅排序",async t=>{
  const p=await open(t);
  await hit(p,"unit","2");
  await expectText(p,"#modal",/上行检测 · F6/);
  await expectText(p,"#modal",/空白/);
  assert.equal(await p.locator(".unit-values").count(),0);
  await close(p);
  assert.equal(await p.evaluate(()=>document.activeElement.dataset.value),"2");
  await hit(p,"unit","10");
  await expectText(p,"#modal",/整幅汇总 · F8/);
  await close(p);
  await p.locator("#direction").selectOption("上行");
  assert.equal(await p.locator(".band").count(),1);
  assert.equal(await p.locator(".end-label").count(),1);
  await hit(p,"expand");
  assert.equal(await p.locator("#modal tbody tr").count(),6);
  await hit(p,"unit","0","#modal");
  await expectText(p,"#modal",/上行检测 · F4/);
  assert.equal(await p.locator(".unit-values b").count(),5);
  await hit(p,"modal-back");
  assert.equal(await p.locator("#modal tbody tr").count(),6);
  await close(p);
  await p.locator("#direction").selectOption("全部");
  await hit(p,"ask","fall");
  await expectText(p,".answer",/下行 K15–K16.*12.6/);
  await expectText(p,".data-table tbody tr:first-child",/下行 K15–K16/);
  await hit(p,"ask","missing");
  await expectText(p,".answer",/上行 K14–K15、下行 K16–K17/);
});
test("三种记录分别回放五轮，步骤、结果和返回的当前轮次一致",async t=>{
  const p=await open(t);
  for (const record of ["assessed","partial","complete"]) {
    await nav(p,"record",record);
    if (record!=="assessed") await p.locator("#direction").selectOption("下行");
    await hit(p,"history",null,"#rail");
    for (let i=0;i<5;i++) {
      await hit(p,"turn",i);
      await expectText(p,"#inspector .detail-head",new RegExp("历史回看.*第 "+(i+1)+" 轮","s"));
      await expectText(p,".replay-box p",/旧答复/);
      await expectText(p,".assistant",/预期答复/);
      assert.equal(await p.locator("#prompt").count(),0,"历史答复不能被新输入改写");
      const output=record!=="assessed" && i!==0;
      assert.equal(await p.locator("#chart,.data-table").count(),output?1:0);
      if (i===3 && output) await tableAudit(p,record==="partial"?50:60);
      if (i===4 && record==="assessed") await expectText(p,".answer",/没有执行/);
    }
    await hit(p,"current",null,"#thread");
    await expectText(p,"#inspector .detail-head",/第 2 轮/);
    if (record!=="assessed") assert.equal(await p.locator("#direction").inputValue(),"下行");
  }
});
test("预设以外的输入不产生伪答复，右侧可独立查阅依据与成果",async t=>{
  const p=await open(t);
  const answer=await textOf(p,".answer");
  await p.locator("#prompt").fill("随意问题 <span> 不执行");
  await p.locator("#prompt").press("Enter");
  await expectText(p,".form-error",/仅支持预设/);
  assert.equal(await textOf(p,".answer"),answer);
  await p.locator(".timeline summary").nth(1).click();
  await expectText(p,".timeline details[open]",/整幅汇总/);
  await hit(p,"tab","evidence");
  await hit(p,"source",null,"#inspector");
  assert.equal(await p.locator("#modal tbody tr").count(),12);
  await close(p);
  await hit(p,"tab","artifacts");
  await hit(p,"all-table",null,"#inspector");
  assert.equal(await p.locator("#modal tbody tr").count(),12);
  await close(p);
  await hit(p,"details");
  assert.equal(await p.locator("#inspector").isVisible(),false);
  await hit(p,"details");
  assert.equal(await p.locator("#inspector").isVisible(),true);
});

const counts=async p=>(await p.locator("#thread .im-key b").allTextContents()).map(Number);
test("多表映射、冲突同值与材质追溯，取消前后项目版本不变",async t=>{
  const p=await open(t);
  await nav(p,"scene","import");
  assert.equal(await p.locator('input[type="file"]').count(),0);
  assert.deepEqual(await counts(p),[6,0,9,1]);
  assert.ok(await action(p,"im-review").isDisabled());
  await hit(p,"im-source-1");
  await expectText(p,"#modal",/起点\(m\).*20000.*破损评分.*原表 PCI/s);
  await close(p);
  await p.locator('[data-change="im-field"]').selectOption("pci");
  assert.deepEqual(await counts(p),[11,1,3,1]);
  await hit(p,"im-duplicate");
  await expectText(p,"#modal",/86.2.*F4.*F3/s);
  await close(p);
  await hit(p,"im-surface");
  await expectText(p,"#modal",/E4.*水泥.*排除.*E5.*待核/s);
  await close(p);
  await hit(p,"im-conflict");
  await expectText(p,"#modal",/87.2.*上行检测.xlsx.*F2.*83.1.*补充检测.csv.*F2/s);
  await hit(p,"im-choose","extra");
  assert.deepEqual(await counts(p),[12,2,1,1]);
  await hit(p,"im-report",null,"#thread");
  assert.equal(await p.locator("#modal tbody tr").count(),16);
  await expectText(p,"#modal tbody tr:nth-child(1)",/仅留来源/);
  await expectText(p,"#modal tbody tr:nth-child(13)",/手动选用/);
  await close(p);
  await hit(p,"im-review");
  await expectText(p,"#modal",/V1 变为 V2.*12 行/s);
  await hit(p,"im-cancel",null,"#modal");
  await expectText(p,".answer",/已取消导入.*V1.*新增 0 行/);
  await hit(p,"im-reset");
  assert.deepEqual(await counts(p),[6,0,9,1]);
});
test("单独选表、忽略列、确认部分记录及刷新恢复",async t=>{
  const p=await open(t);
  await nav(p,"scene","import");
  const check=i=>p.locator(`[data-change=im-source][value="${i}"]`);
  for(const i of [0,1,2]) await check(i).uncheck();
  await expectText(p,".answer",/先选择/);
  assert.ok(await action(p,"im-review").isDisabled());
  await check(1).check();
  await p.locator('[data-change="im-field"]').selectOption("ignore");
  assert.deepEqual(await counts(p),[0,0,6,0]);
  assert.ok(await action(p,"im-review").isDisabled());
  await check(0).check();
  assert.deepEqual(await counts(p),[6,0,6,0]);
  await check(2).check();
  await p.locator('[data-change="im-field"]').selectOption("pci");
  await hit(p,"im-review");
  await hit(p,"im-confirm");
  await expectText(p,".answer",/V2.*新增 11 行.*没有写入真实项目/);
  assert.equal(await p.locator("[data-change=im-source]").count(),0);
  await nav(p,"scene","forecast");
  await expectText(p,".assistant",/V3/);
  await nav(p,"scene","import");
  await expectText(p,".assistant",/V2/);
  await p.reload();
  await nav(p,"scene","import");
  await expectText(p,".assistant",/V1/);
});
test("预算 15.5 → 9 → 回看原版 → 返回 9 → 18，项目进退和进场费准确",async t=>{
  const p=await open(t);
  await nav(p,"scene","budget");
  await expectText(p,".answer",/先安排 A.*剩余 5.5 万元.*差 2.5 万元/);
  await hit(p,"bd-item","B");
  await expectText(p,"#modal",/差 2.5 万元/);
  await close(p);
  await hit(p,"bd-cost",null,"#thread");
  await expectText(p,"#modal",/3,500 m² × 24.*84,000.*3,500 m² × 20.*70,000.*两次进场费.*12,000/s);
  await close(p);
  await hit(p,"bd-set","9");
  await expectText(p,".answer",/先安排 B.*8 万元.*剩余 1 万元.*超出预算 1 万元.*A 退出、B 加入/);
  await hit(p,"bd-diff",null,"#thread");
  await expectText(p,"#modal",/A 退出.*B 加入.*15.5 万元.*9 万元/s);
  await close(p);
  await hit(p,"bd-original");
  await expectText(p,".answer",/先安排 A.*剩余 5.5 万元.*当前预算仍为 9 万元/);
  await expectText(p,"#inspector",/只读回看/);
  assert.equal(await p.locator("#bd-amount").count(),0);
  await hit(p,"bd-return",null,"#thread");
  assert.equal(await p.locator("#bd-amount").inputValue(),"9");
  await hit(p,"bd-set","18");
  await expectText(p,".answer",/A、B 均可安排.*剩余 0 万元/);
  await expectText(p,".bd-list",/优先调查.*继续观察/s);
  await hit(p,"bd-options",null,"#thread");
  assert.equal(await p.locator("#modal tbody tr").count(),4);
  await expectText(p,".bd-best",/A＋B.*18.*3.*选用/s);
});
test("预算临界值、自定金额和不合规输入不污染当前情景",async t=>{
  const p=await open(t);
  await nav(p,"scene","budget");
  for(const [amount,chosen] of [[0,""],[7.9,""],[8,"B"],[9,"B"],[9.9,"B"],[10,"A"],[15.5,"A"],[17.9,"A"],[18,"AB"],[30,"AB"]]){
    await p.locator("#bd-amount").fill(String(amount));
    await p.locator("#bd-amount").press("Enter");
    const ids=await p.locator(".bd-row:has(.bd-chosen) .bd-mark").allTextContents();
    assert.equal(ids.join(""),chosen);
    assert.doesNotMatch(await textOf(p,"#main"),/NaN|Infinity/);
  }
  for(const bad of ["","-1","8.04","1000"]) {
    await p.locator("#bd-amount").fill(bad);
    await hit(p,"bd-apply");
    assert.equal(await p.locator("#bd-amount").evaluate(el=>el.validity.valid),false);
    await expectText(p,".bd-heading",/30 万元/);
  }
});
for(const width of [1440,1366,1101,1024,850,768,390,360,320]) test("工作台适配和抽屉键盘操作 "+width,async t=>{
  const p=await open(t,width,width>1100?800:844);
  await layout(p);
  await shot(p,"trend-"+width);
  if(width<=850) {
    await hit(p,"details");
    await hit(p,"tab","evidence","#drawer");
    await hit(p,"source",null,"#drawer");
    await layout(p);
    await close(p);
    assert.equal(await p.locator("#drawer").isVisible(),true);
    await p.keyboard.press("Escape");
    await p.locator("#drawer").waitFor({state:"hidden"});
    assert.equal(await p.evaluate(()=>document.activeElement.dataset.action),"details");
  }
  await nav(p,"record","partial");
  await hit(p,"ask","all");
  await layout(p);
  await tableAudit(p,50);
  await hit(p,"expand");
  await layout(p);
  await close(p);
  await nav(p,"history");
  await hit(p,"turn","4");
  await layout(p);
  await shot(p,"history-"+width);
  await hit(p,"current",null,"#thread");
  await nav(p,"scene","import");
  await p.locator('[data-change="im-field"]').selectOption("pci");
  await layout(p);
  await shot(p,"import-"+width);
  await hit(p,"im-conflict");
  await layout(p);
  await shot(p,"conflict-"+width);
  await hit(p,"im-choose","base");
  await hit(p,"im-review");
  await hit(p,"im-cancel",null,"#modal");
  await expectText(p,".answer",/V1.*新增 0 行/);
  await nav(p,"scene","budget");
  await hit(p,"bd-set","9");
  await layout(p);
  await shot(p,"budget-"+width);
  await hit(p,"bd-cost",null,"#thread");
  await layout(p);
  await close(p);
  await nav(p,"guide");
  await layout(p);
  assert.equal(await p.locator(".guide-results > div").count(),6);
  await hit(p,"scene","forecast","#modal");
  await layout(p);
  assert.equal(await p.locator("dialog[open]").count(),0);
});
