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
      case "GET /health": return send({mode:"offline", version:"5.5"});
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
  await page.locator('[name="display_name"]').fill(project.display_name);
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
