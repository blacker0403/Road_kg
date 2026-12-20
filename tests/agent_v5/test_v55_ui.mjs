// Run with node --test tests/agent_v5/test_v55_ui.mjs and Playwright on NODE_PATH.
// All requests are intercepted. No server, production data or model calls are needed.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
const { chromium } = createRequire(import.meta.url)("playwright");
const base = "http://127.0.0.1:18951";
const assets = new Map(["index.html", "ui.js", "ui.css"].map(name =>
  [name === "index.html" ? "/" : "/v55-static/" + name,
    fileURLToPath(new URL("../../app/agent_v5_5/" + name, import.meta.url))]));
const hostile = '<img src=x onerror="window.injected=1">';
const route = "/api/v5_5/artifacts/item1?sid=s1&format=";
const result = {
  delivery_status:"partial", answer:hostile, warnings:["缺少方向"], model_used:false,
  evidence:[{id:"a", title:hostile, summary:"测试依据"}], steps:["核对字段"],
  artifacts:[
    {title:"核算单", columns:["名称", "PCI", "差值"], row_count:1,
      preview:[{名称:hostile, PCI:0, 差值:null}], download_url:route+"csv", preview_url:route+"html"},
    {title:hostile, download_url:"javascript:alert(1)", preview_url:"//example.org"+route+"html"}
  ]
};

for (const width of [1366, 825, 360]) test("V5.5 offline workflow " + width, async t => {
  const browser = await chromium.launch({channel:process.env.CHROME_CHANNEL || "chrome", headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width, height:790}, serviceWorkers:"block"});
  page.setDefaultTimeout(4000);
  const errors = [], requests = [], turns = [], uploads = [];
  page.on("pageerror", error => errors.push(error.message));
  const empty = {project_id:"empty", display_name:"无项目咨询", materials:[]};
  const project = {project_id:"p1", display_name:"临时路段".repeat(10), years:[2025], unit_count:1, materials:[]};
  const session = {session_id:"s1", project_id:"p1", title:hostile, updated_at:"2026-01-02T01:20:00"};
  const projects = [empty];
  await page.route("**/*", async request => {
    const req = request.request(), url = new URL(req.url());
    if (url.origin !== base) { errors.push(req.url()); return request.abort(); }
    if (assets.has(url.pathname)) return request.fulfill({path:assets.get(url.pathname)});
    const key = req.method()+" "+url.pathname.replace("/api/v5_5", "");
    const send = json => request.fulfill({json});
    switch (key) {
      case "GET /health": return send({mode:"offline", version:"5.5", upload_limits_mib:{project:100, material:10}});
      case "GET /projects": return send({projects});
      case "POST /projects":
        uploads.push(req.postData());
        if (uploads.length === 1) return request.fulfill({status:422, json:{detail:"检测表字段有误"}});
        projects.push(project);
        return send(project);
      case "POST /projects/p1/materials":
        uploads.push(req.postData());
        project.materials.push({filename:hostile, kind:"txt"});
        return send(project);
      case "GET /sessions": return send({sessions:turns.length ? [session] : []});
      case "POST /sessions": return send(session);
      case "GET /sessions/s1": return send({...session, turns});
      case "POST /sessions/s1/chat": {
        const {message} = req.postDataJSON();
        requests.push(message);
        if (requests.length === 1) return request.fulfill({status:422, json:{detail:"范围有误"}});
        turns.push({message,result});
        return send(result);
      }
      default: errors.push(key); return request.abort();
    }
  });
  const ui = id => page.locator("#" + id);
  await page.goto(base);
  assert.match(await ui("prompts").innerText(), /滚动排期/);
  await ui("examples").press("Enter");
  await ui("guide").waitFor();
  assert.ok(await ui("guide").evaluate(el => el.scrollWidth <= el.clientWidth));
  assert.equal(await ui("tryExample").isDisabled(), true);
  for (const [id, pattern] of [["sampleCsv", /起点m,终点m/], ["sampleSheet", /代号.*候选工作.*资源.*效果.*负担/]]) {
    const [file] = await Promise.all([page.waitForEvent("download"), ui(id).click()]);
    assert.match(await readFile(await file.path(), "utf8"), pattern);
  }
  await page.keyboard.press("Escape");
  assert.equal(await page.evaluate(() => document.activeElement.id), "examples");
  await ui("upload").click();
  assert.match(await ui("format").textContent(), /CSV.*XLSX.*100 MiB/);
  await page.locator('[name="display_name"]').fill(project.display_name);
  if (width === 1366) {
    await ui("file").evaluate(input => {
      const files = new DataTransfer();
      const chunk = new Blob([new Uint8Array(1024 ** 2)]);
      files.items.add(new File([...Array(100).fill(chunk), "x"], "over.csv"));
      input.files = files.files;
    });
    await ui("confirm").click();
    await ui("error").getByText(/超过 100 MiB/).waitFor();
    assert.equal(uploads.length, 0);
  }
  const file = name => ui("file").setInputFiles({name, mimeType:"text/plain", buffer:Buffer.from("PCI\n0")});
  await file("broken.csv");
  await ui("confirm").click();
  await ui("error").getByText("检测表字段有误").waitFor();
  assert.equal(await page.evaluate(() => document.activeElement.id), "file");
  await file("sample.csv");
  await ui("confirm").click();
  await page.getByText("检测表已导入", {exact:false}).waitFor();
  assert.equal(await page.evaluate(() => document.body.scrollWidth), width);
  assert.equal(await ui("send").isDisabled(), true);
  await ui("prompts").locator("button").first().click();
  const original = await ui("message").inputValue();
  assert.match(original, /PCI/);
  await ui("send").click();
  await page.getByText("范围有误").waitFor();
  assert.equal(await ui("message").inputValue(), original);
  await ui("upload").click();
  assert.match(await ui("format").textContent(), /DOCX.*10 MiB/);
  await file("note.txt");
  await ui("confirm").click();
  await page.getByText("资料已加入", {exact:false}).waitFor();
  assert.match(uploads[1], /name="stake_unit"/);
  assert.doesNotMatch(uploads[2], /name="display_name"/);
  assert.equal(await ui("message").inputValue(), original);
  await ui("examples").click();
  assert.ok(await ui("tryExample").isDisabled());
  await ui("closeGuide").click();
  assert.equal(await ui("message").inputValue(), original);
  await ui("composer").evaluate(form => {form.requestSubmit(); form.requestSubmit();});
  await page.locator("article .answer").waitFor();
  await page.waitForFunction(() => !document.querySelector("#new").disabled);
  await ui("examples").click();
  await ui("tryExample").click();
  assert.match(await ui("message").inputValue(), /效果优先/);
  assert.equal(await page.evaluate(() => document.activeElement.id), "message");
  assert.deepEqual(requests, [original, original]);
  assert.equal(await page.locator("article a").count(), 2);
  assert.deepEqual(await page.locator("td").allTextContents(), [hostile, "0", "—"]);
  await page.locator("article summary").click();
  await page.getByText("测试依据").waitFor();
  await page.getByText("补充或修改原问题").click();
  assert.equal(await ui("message").inputValue(), original);
  if (width < 800) await ui("menu").click();
  await ui("refresh").click();
  await page.waitForFunction(() => !document.querySelector("#refresh").disabled);
  assert.equal(await ui("message").inputValue(), original);
  await page.reload();
  await page.locator("article .answer").waitFor();
  assert.equal(await page.locator("article .answer").innerText(), hostile);
  assert.equal(await page.locator("img").count(), 0);
  assert.equal(await page.evaluate(() => window.injected), undefined);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
  assert.ok(await ui("feed").evaluate(feed => feed.scrollWidth <= feed.clientWidth));
  if (process.env.UI_PREVIEW) await page.screenshot({path:process.env.UI_PREVIEW + "/chat-" + width + ".png"});
  await ui("message").fill("清空草稿后应禁用发送");
  if (width < 800) await ui("menu").click();
  await ui("new").click();
  await ui("welcome").waitFor();
  assert.equal(await ui("send").isDisabled(), true);
  if (process.env.UI_PREVIEW) await page.screenshot({path:process.env.UI_PREVIEW + "/start-" + width + ".png"});
  if (width < 800) await ui("menu").click();
  await ui("history").locator("button").first().click();
  await page.locator("article .answer").waitFor();
  if (width < 800) await ui("menu").click();
  await ui("project").selectOption("empty");
  await ui("welcome").waitFor();
  assert.equal(await page.locator("article").count(), 0);
  assert.equal(await ui("history").locator("button").count(), 0);
  assert.equal(await ui("heading").textContent(), "无项目咨询");
  assert.deepEqual(errors, []);
});

for (const [width, timezoneId, expected] of [
  [360, "Asia/Shanghai", "2026-01-02 09:20"],
  [1100, "America/New_York", "2026-01-01 20:20"]
]) test("Worksheet and local history " + width, async t => {
  const browser = await chromium.launch({channel:process.env.CHROME_CHANNEL || "chrome", headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width,height:750}, timezoneId, serviceWorkers:"block"});
  page.setDefaultTimeout(3500);
  const project = {project_id:"p1", display_name:"模拟路段", years:[2025], unit_count:2,
    materials:[{filename:"核对工作单.md",kind:"other"}]};
  const sessions = ["2026-01-02T01:20:00.123456Z", "2026-01-02T03:20:00+02:00",
    "2026-01-02T01:20:00", "2026-02-30T10:00:00Z", 123].map((updated_at, i) =>
      ({updated_at, session_id:"s"+i, project_id:"p1", title:"模拟对话 "+i}));
  const answer = "保留原始工作单。\n\n" + "甲资源充足，乙超限，当前只做假设试算。".repeat(12) + hostile;
  const columns = ["组合","来源","工作","资源单位","资源","余量","效果","核验","用户点选","目标优选"];
  const preview = [
    {组合:"C",来源:1,工作:"作业一",资源单位:"万元",资源:25,余量:0,效果:9,核验:"资源可行",用户点选:false,目标优选:true},
    {组合:"D",来源:2,工作:"作业二",资源单位:"万元",资源:28,余量:-3,效果:12,核验:"超限3",用户点选:true,目标优选:null}
  ];
  const worksheet = {columns, preview, row_count:2, title:"工作单与情景试算", download_url:route+"csv", preview_url:route+"html"};
  const warnings=["原始工作单。",hostile,"注意适用范围。","注意适用范围。"];
  const turns = [{message:"比较模拟方案",result:{answer,warnings,delivery_status:"partial",model_used:false,artifacts:[worksheet]}}];
  await page.route("**/*", request => {
    const url = new URL(request.request().url());
    if (url.origin !== base) return request.abort();
    if (assets.has(url.pathname)) return request.fulfill({path:assets.get(url.pathname)});
    const json = new Map([["/health",{mode:"offline"}],["/projects",{projects:[project]}],
      ["/sessions",{sessions}],["/sessions/s0",{...sessions[0],turns}]]).get(url.pathname.replace("/api/v5_5",""));
    return json ? request.fulfill({json}) : request.abort();
  });
  await page.goto(base);
  if (width < 800) await page.click("#menu");
  await page.locator("#history button").first().waitFor();
  assert.deepEqual(await page.locator("#history small").allTextContents(),[expected,expected,expected,"时间未知","时间未知"]);
  assert.equal(await page.locator("#materials").textContent(), "核对工作单.md");
  await page.locator("#history button").first().click();
  await page.locator("article .answer").waitFor();
  assert.equal(await page.locator(".answer").textContent(),answer);
  assert.deepEqual(await page.locator(".answer .warning").allTextContents(),warnings.slice(0,2));
  assert.deepEqual(await page.locator("article > .warning").allTextContents(),["注意适用范围。"]);
  assert.equal(await page.locator("article img").count(),0);
  assert.equal(await page.locator(".meta").textContent(),"本地处理");
  assert.ok(await page.locator(".answer > span").count()>1);
  assert.equal(await page.locator("img").count(),0);
  const headers=await page.locator("th").allTextContents();
  assert.deepEqual(headers.slice(0,4),["组合","核验","用户点选","目标优选"]);
  assert.deepEqual([...headers].sort(),[...columns].sort());
  assert.deepEqual((await page.locator("tbody tr").last().locator("td").allTextContents()).slice(0,4),["D","超限3","是","—"]);
  assert.equal(await page.locator("figure a[download]").getAttribute("href"),base+route+"csv");
  const jump=page.locator("article .worksheetJump");
  assert.match(await jump.textContent(),/点选 D/);
  assert.match(await jump.textContent(),/超限3/);
  assert.doesNotMatch(await jump.textContent(),/甲|乙/);
  assert.ok(await jump.evaluate(el=>el.getBoundingClientRect().bottom<document.querySelector("footer").getBoundingClientRect().top));
  if (process.env.UI_PREVIEW) await page.screenshot({path:process.env.UI_PREVIEW+"/summary-"+width+".png"});
  await jump.press("Enter");
  assert.ok(await page.locator(".scroll").evaluate(el=>document.activeElement===el));
  assert.ok(await page.locator("th").nth(3).evaluate(el=>el.getBoundingClientRect().right<=el.closest(".scroll").getBoundingClientRect().right));
  if (width < 800) for (const sel of ["#menu","#upload","#examples","#send","figure a",".worksheetJump"]) {
    assert.ok(await page.locator(sel).first().evaluate(el=>el.getBoundingClientRect().height>=44),sel);
  }
  if (process.env.UI_PREVIEW) await page.screenshot({path:process.env.UI_PREVIEW+"/worksheet-"+width+".png"});
});

test("V5.5 review preview preserves source fields and keyboard navigation", async t => {
  const browser = await chromium.launch({channel:process.env.CHROME_CHANNEL || "chrome", headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:390,height:844}, serviceWorkers:"block"});
  page.setDefaultTimeout(5000);
  const item = {title:"委托事项逐段核验",row_count:1,preview:[
    {路线:"示例",行号:"甲",核查事项:"结构与工艺",未核字段:hostile,核验状态:"待核",复核办法:"保留原件"}]};
  const sessions = [{session_id:"s0",project_id:"empty",title:"复核"}];
  const turns = [{message:"复核工艺",result:{delivery_status:"partial",answer:"按原件核对。",artifacts:[item]}}];
  await page.route("**/*", route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (assets.has(url.pathname)) return route.fulfill({path:assets.get(url.pathname)});
    const data = new Map([["/health",{mode:"offline"}],["/projects",{projects:[{project_id:"empty",display_name:"测试",materials:[]}]}],
      ["/sessions",{sessions}],["/sessions/s0",{...sessions[0],turns}]]).get(url.pathname.replace("/api/v5_5",""));
    return data ? route.fulfill({json:data}) : route.abort();
  });
  await page.goto(base);
  await page.click("#menu");
  await page.locator("#history button").click();
  await page.getByRole("button",{name:"查看逐段核验 ↓"}).press("Enter");
  assert.ok(await page.locator(".scroll").evaluate(el => document.activeElement === el));
  assert.deepEqual(await page.locator("th").allTextContents(),["行号","核查事项","核验状态","未核字段","复核办法","路线"]);
  assert.equal(await page.locator(".auditText").first().textContent(),hostile);
  assert.equal(await page.locator("img").count(),0);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),390);
});

test("Annual comparison keeps every alternative, renders zero and missing data, and works with arrow keys", async t => {
  const browser = await chromium.launch({channel:process.env.CHROME_CHANNEL || "chrome", headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:360,height:790}, serviceWorkers:"block"});
  page.setDefaultTimeout(5000);
  const trajectory = [
    {label:"表处", first:2030, metric:"PCI", scores:[90,87,84], cost:15, balance:0},
    {label:hostile, first:2030, metric:"PCI", scores:[90,89,88], cost:28, balance:-13},
    {label:"待复核", first:2030, metric:"PCI", scores:[90,null,null], cost:null, balance:null}
  ];
  const item = {title:"基准与假设对照",row_count:9,preview:[{方案:"表处",推演年:2030,推演分:90}],trajectory};
  const sessions = [{session_id:"s0",project_id:"empty",title:"费用与性能"}];
  const turns = [{message:"按三种方案比较",result:{delivery_status:"partial",answer:"仅按给定假设比较。",artifacts:[item]}}];
  await page.route("**/*", route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (assets.has(url.pathname)) return route.fulfill({path:assets.get(url.pathname)});
    const data = new Map([["/health",{mode:"offline"}],["/projects",{projects:[{project_id:"empty",display_name:"测试",materials:[]}]}],
      ["/sessions",{sessions}],["/sessions/s0",{...sessions[0],turns}]]).get(url.pathname.replace("/api/v5_5",""));
    return data ? route.fulfill({json:data}) : route.abort();
  });
  await page.goto(base);
  await page.click("#menu");
  await page.locator("#history button").click();
  const trend = page.locator(".trajectory");
  const slider = trend.getByRole("slider",{name:"对照年份"});
  const output = trend.locator("output");
  assert.equal(await output.textContent(),"2032 年");
  assert.deepEqual(await trend.locator(".reading").allTextContents(), ["84","88","待核"]);
  assert.match(await trend.innerText(), /余 0/);
  assert.match(await trend.innerText(), /超 13/);
  assert.equal(await trend.locator("img").count(),0);
  await slider.press("ArrowLeft");
  assert.equal(await output.textContent(),"2031 年");
  assert.deepEqual(await trend.locator(".reading").allTextContents(), ["87","89","待核"]);
  await slider.press("Home");
  assert.deepEqual(await trend.locator(".reading").allTextContents(), ["90","90","90"]);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),360);
  assert.equal(await trend.evaluate(el => el.scrollWidth <= el.clientWidth), true);
  item.trajectory = [
    {kind:"sensitivity",label:"历史斜率", first:2030, metric:"PCI", scores:[90,88,86]},
    {kind:"sensitivity",label:"按小数代入", first:2030, metric:"PCI", scores:[90,87.98,85.96]},
    {kind:"sensitivity",label:"按百分点代入", first:2030, metric:"PCI", scores:[90,86,82]}
  ];
  await page.reload();
  await trend.waitFor();
  assert.match(await trend.innerText(), /单位敏感性/);
  assert.doesNotMatch(await trend.innerText(), /初投|预算|万元/);
  assert.deepEqual(await trend.locator(".reading").allTextContents(), ["86","85.96","82"]);
  await slider.press("ArrowLeft");
  assert.deepEqual(await trend.locator(".reading").allTextContents(), ["88","87.98","86"]);
  assert.equal(await trend.evaluate(el => el.scrollWidth <= el.clientWidth), true);
});


test("Commission, supplemental and cost checks keep decision columns first on a phone", async t => {
  const browser = await chromium.launch({channel:process.env.CHROME_CHANNEL || "chrome",headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:390,height:800},serviceWorkers:"block"});
  page.setDefaultTimeout(5000);
  const items = [
    {title:"主项逐段复核",preview:[{路线:"甲",年份:2025,行号:"行乙",指标:"纵缝",原列值:0,原列状态:"零值",主项:"病害复核"}]},
    {title:"补充陈述与原表对照",preview:[{来源:"口述",影响:"待核",陈述年份:2024,指标:"PCI",陈述值:89,原表值:88,条件差额分:1,核查项:"补充分项"}]},
    {title:"项目取舍与分期核查",preview:[{本年动作:"复核",保留方案:"甲",核查项:"增量缺口",待加入:"丙",新增缺口:0,资源单位:"万元",合选核验:"资源可行"}]},
    {title:"逐段判据与分向需求",preview:[{原分减界值:0,行号:"行乙",方向:"上行",判据指标:"PCI",单项判定:"等值端点待核"}]},
    {title:"养护等待期轨迹与累计损失",preview:[{累计损失分年:0,推演年:2030,指标:"PQI",来源:"本轮假设"}]},
    {title:"同址病害与指标跟踪",preview:[{调查安排:"加密待核",对照依据:"表内",前期行号:"行甲",行号:"行乙",横缝原列差:0}]},
    {title:"空间覆盖与插补核查",preview:[{年份:2022,并集米:350,空档米:0,核查项:"覆盖并集"}]},
    {title:"预测指标覆盖与检测条件复核",preview:[{条件缺项:"版本",核查项:"同址条件对照",指标:"PCI",原始分差:0}]},
    {title:"抗滑介入时点与折现对照",preview:[{分析年:2,候选介入年:4,核查项:"年度轨迹",道路现值万元:0}]},
    {title:"逐项追档与补测队列",preview:[{责任岗位:"检测岗",指标顺位:1,行号:"行甲",指标:"车辙",预留元:0}]},
    {title:"工法与分期条件对照",preview:[{基层核对状态:"待核",基层陈述:"柔性基层",行号:"行乙",RDI:0}]},
    {title:"工作单与情景试算",preview:[{年末值:0,指标:"PCI",情景:"丁",触阈判定:"本期首次触达",触阈规则:"≤",判据界值分:0}]},
    {title:"指标与原表核查",preview:[{范围状态:"候选原值，未筛选",行号:"丙",筛选结论:"阈值待核",起点m:0}]},
    {title:"跨年与成因核查",preview:[{中间偏离分:0,核查项:"取样截面对照",指标:"RQI",两段反向:false}]},
    {title:"委托假设核验",preview:[{同段被支配:false,试算费用万元:0,区间:"区间甲",入选组合:"组合1、组合2",方案:"例甲"}]},
    {title:"跨期基准与外部条件复核",preview:[{关联记录数:0,证据性质:"待核",基准判断:"待定位",类型:"设施变更",设施:"互通"}]},
    {title:"工作单与情景试算",preview:[{指标:"PQI",临界年均降幅:0,来源:"段甲",界值分:62,界值指标:"PCI",情景年份:2021}]},
    {title:"项目取舍与分期核查",preview:[{费用依据:"另核",待核段数:0,"记录覆盖率%":50,方案:"乙",覆盖段数:2,核查项:"方案覆盖核算"}]},
    {title:"通行与施工安排对照",preview:[{未覆盖米:0,通行影响分级:"若采用甲为高",核查项:"逐段核验",行号:"段乙"}]},
    {title:"指标与原表核查",preview:[{方向核对:"已识别",起点m:0,行号:"段甲",方向:"上行"}]},
    {title:"指标与原表核查",preview:[{年份:2021,行号:"段甲",类型:"分组统计",RQI复算减陈述分:0}]},
    {title:"工作单与情景试算",preview:[{余额:0,年度:2035,整套核验:"逐年可行",用户点选:true,方案:"己"}]},
    {title:"工作单与情景试算",preview:[{余量:0,资源:9,目标位次:2,核验:"资源可行",组合:"丙"}]},
    {title:"工作单与情景试算",preview:[{指标:"PCI",年末值:82,情景年份:2027,本年等待分差:3,累计等待分年:6,情景:"每年折减"}]},
    {title:"委托事项逐段核验",preview:[{路线:"甲",未核字段:"签收",核查事项:"计划变更与交接",审批登记状态:"未提供",在途变更状态:"待复核",引用对照:"引用前版",行号:"段甲"}]},
    {title:"工法与分期条件对照",preview:[{陈述PCI:83,适用状态:"原始证据待核",证据性质:"委托陈述",候选:"加铺",陈述路面:"水泥"}]},
    {title:"工作单与情景试算",preview:[{覆盖行数:5,核验:"逾期3天",比较重点:true,用户点选:false,交件日序:77,最迟交件日序:74,余裕天数:-3,安排:"庚",陈述交件日序:78,陈述减复算天数:1}]},
    {title:"跨期变化与情景取舍",preview:[{性质:"假设",推演减实测分:0,来源:"段丙",推演分:79,实测分:79,推演年:2032,实测对照:"同址同口径",指标:"PCI"}]},
    {title:"分项复核顺序",preview:[{先核分项:"PCI",年份:2030,区段起点m:0,行号:"段甲",区段终点m:200,复核区段:"R0001",区段记录数:2,复核条件:"分项复查"}]},
    {title:"跨资料核对底稿",preview:[{对应范围:"委托整体",应核原件:"编制表",核查事项:"签认异常登记",事项序号:1,异常类型:"签认栏空白",核对状态:"待核原件及授权"}]},
    {title:"指标与原表核查",preview:[{方向:"上行",起点m:0,终点m:100,构造物衔接:"桥梁→路基",行号:"段甲",统一编号:"SEG-0001",原记录数:1}]},
    {title:"通行与施工安排对照",preview:[{完工PCI:null,核查项:"错峰施工",窗口余量天:0,顺序:"甲→乙",作业期暴露车次:2500,后段等待损失分:0.02,后段开工前PCI试算:81.98,绕行成本万元:24}]},
    {title:"基准与假设对照",preview:[{来源:"假设",核查项:"调查与中修取舍",串行工期天:13,调查后仍中修万元:36,"盈亏平衡比例%":12.5,中修年均万元:null}]}
  ];
  const sessions=[{session_id:"s0",project_id:"empty",title:"主项复核"}];
  const turns=[{message:"对照复核",result:{delivery_status:"partial",answer:"核对原表。",artifacts:items}}];
  await page.route("**/*", route => {
    const url=new URL(route.request().url());
    if (url.origin!==base) return route.abort();
    if (assets.has(url.pathname)) return route.fulfill({path:assets.get(url.pathname)});
    const data=new Map([["/health",{mode:"offline"}],["/projects",{projects:[{project_id:"empty",display_name:"测试",materials:[]}]}],
      ["/sessions",{sessions}],["/sessions/s0",{...sessions[0],turns}]]).get(url.pathname.replace("/api/v5_5",""));
    return data?route.fulfill({json:data}):route.abort();
  });
  await page.goto(base);
  await page.click("#menu");
  await page.locator("#history button").click();
  for (const [i,label] of ["主项复核","口述对照","项目取舍","分向判据","等待损失","病害跟踪","缺段与插补","覆盖与条件","介入时点","补测队列","工法与分期对照","情景试算","原表核查","跨年核查","假设核验","基准复核","情景试算","项目取舍","通行分级与安排","原表核查","原表核查"].entries()) {
    await page.getByRole("button",{name:"查看"+label+" ↓"}).nth(({16:1,17:1,19:1,20:2})[i]||0).press("Enter");
    const box=page.locator(".scroll").nth(i);
    assert.ok(await box.evaluate(el=>document.activeElement===el));
    const keys=await box.locator("th").allTextContents();
    assert.equal(keys[0],["行号","核查项","核查项","行号","来源","前期行号","核查项","核查项","候选介入年","行号","行号","情景","行号","核查项","区间","类型","来源","方案","核查项","行号","类型"][i]);
    if (i===17) assert.deepEqual(keys.slice(0,4),["方案","核查项","覆盖段数","待核段数"]);
    if (i===18) assert.deepEqual(keys.slice(0,3),["核查项","行号","通行影响分级"]);
    if (i===19) assert.deepEqual(keys.slice(0,3),["行号","方向","方向核对"]);
    if (i===20) assert.deepEqual(keys.slice(0,3),["类型","行号","RQI复算减陈述分"]);
    if (i===15) assert.deepEqual(keys.slice(0,3),["类型","设施","基准判断"]);
    if (i===16) assert.deepEqual(keys.slice(0,5),["来源","情景年份","界值指标","界值分","临界年均降幅"]);
    if (i===14) assert.deepEqual(keys.slice(0,4),["区间","方案","入选组合","试算费用万元"]);
    assert.equal(keys.length,Object.keys(items[i].preview[0]).length);
    if (i!==1) assert.ok((await box.locator("td").allTextContents()).includes("0"));
  }
  const tail = page.locator(".scroll").nth(21);
  assert.deepEqual((await tail.locator("th").allTextContents()).slice(0,4),["方案","年度","整套核验","用户点选"]);
  assert.match(await page.locator(".worksheetJump").filter({hasText:"点选 己"}).innerText(), /逐年可行/);
  for (const [i,order] of [
    [23,["情景","情景年份","累计等待分年","本年等待分差","年末值"]],
    [24,["行号","引用对照","审批登记状态","在途变更状态"]],
    [25,["候选","证据性质","适用状态","陈述路面"]],
    [26,["安排","核验","比较重点","用户点选","交件日序","最迟交件日序","余裕天数","陈述交件日序","陈述减复算天数"]]
  ]) {
    const box = page.locator(".scroll").nth(i);
    assert.deepEqual((await box.locator("th").allTextContents()).slice(0,order.length),order);
    assert.equal(await box.locator("td").count(),Object.keys(items[i].preview[0]).length);
  }
  const focus=page.locator(".worksheetJump").filter({hasText:"重点 庚"});
  assert.match(await focus.innerText(), /逾期3天/);
  assert.doesNotMatch(await focus.innerText(), /点选/);
  await focus.press("Enter");
  assert.ok(await page.locator(".scroll").nth(26).evaluate(el=>document.activeElement===el));
  for (const [offset,[label,n,order]] of [
    ["跨期对照",0,["指标","推演年","推演分","实测分","推演减实测分","实测对照"]],
    ["复核顺序",0,["复核区段","区段起点m","区段终点m","区段记录数","复核条件","行号"]],
    ["跨资料核对",0,["核查事项","事项序号","异常类型","核对状态","应核原件"]],
    ["原表核查",3,["统一编号","行号","起点m","终点m","构造物衔接"]],
    ["通行分级与安排",1,["顺序","窗口余量天","作业期暴露车次","绕行成本万元","后段等待损失分","后段开工前PCI试算"]],
    ["假设对照",0,["核查项","调查后仍中修万元","串行工期天","盈亏平衡比例%"]]
  ].entries()) {
    const i = 27 + offset;
    const button=page.getByRole("button",{name:"查看"+label+" ↓",exact:true}).nth(n);
    await button.press("Enter");
    const box=page.locator(".scroll").nth(i);
    assert.ok(await box.evaluate(el=>document.activeElement===el));
    const keys=await box.locator("th").allTextContents();
    assert.deepEqual(keys.slice(0,order.length),order);
    const original=items[i].preview[0];
    assert.deepEqual(keys.toSorted(), Object.keys(original).toSorted());
    assert.deepEqual(await box.locator("td").allTextContents(),keys.map(k=>String(original[k]??"—")));
  }
  assert.deepEqual((await page.locator(".scroll").nth(22).locator("th").allTextContents()).slice(0,3),["组合","核验","目标位次"]);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
});
