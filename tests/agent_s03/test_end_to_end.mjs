// Browser acceptance against a disposable loopback server and synthetic originals.
import {test} from "node:test";
import {createRequire} from "node:module";
import {spawn, execFileSync} from "node:child_process";
import {once} from "node:events";
import {mkdtemp, writeFile} from "node:fs/promises";
import {fileURLToPath} from "node:url";
import {createServer} from "node:net";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import assert from "node:assert/strict";

const {chromium} = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const python = process.env.S03_PYTHON || join(root, ".venv/bin/python");
const header = "路线,方向,车道,起点(m),终点(m),检测年,路面类型,标准PCI";
const row = "G1,上行,1,12000,12100,2025,沥青,88";
const button = (page, name) => page.getByRole("button", {name, exact:true});
const click = (page, name) => button(page, name).click();
const see = (page, text) => page.getByText(text, {exact:true}).first().waitFor();
const load = (page, files) => page.getByLabel("选择原始检测表").setInputFiles(files);
async function capture(page, name) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, name);
  if (process.env.S03_SHOTS) await page.screenshot({path:join(process.env.S03_SHOTS, name + ".png")});
}

async function start(t, width = 1440) {
  const dir = await mkdtemp(join(tmpdir(), "road-agent-s03-"));
  const reserve = createServer();
  reserve.listen(0, "127.0.0.1");
  await once(reserve, "listening");
  const {port} = reserve.address();
  reserve.close();
  await once(reserve, "close");
  const host = "http://127.0.0.1:" + port;
  const proc = spawn(python, ["-B", "scripts/agent_s03/run_workbench.py", "--state-dir", join(dir,"state"),
    "--mode", "offline", "--port", String(port)], {cwd:root, env:{...process.env, PYTHONPATH:".:src"}});
  let log = "";
  proc.stderr.on("data", s => log += s);
  t.after(async () => {
    if (proc.exitCode === null && proc.signalCode === null) {
      proc.kill("SIGTERM");
      await once(proc, "exit");
    }
  });
  const catalog = async () => (await fetch(host + "/api/s03/bootstrap")).json();
  for (let i = 0; i < 120; i++) {
    if (proc.exitCode !== null) throw Error(log.slice(-300));
    try { if ((await catalog()).mode === "offline") break; } catch {}
    await delay(100);
  }
  assert.equal((await catalog()).mode, "offline");
  const browser = await chromium.launch({headless:true, channel:process.env.CHROME_CHANNEL});
  const page = await browser.newPage({viewport:{width,height:900}, locale:"zh-CN"});
  const errors = [], writes = [];
  page.setDefaultTimeout(6000);
  page.on("pageerror", e => errors.push(e.message));
  page.on("request", r => {
    const url = new URL(r.url());
    if (url.origin !== host) errors.push("unexpected external request");
    if (r.method() === "POST") writes.push(url.pathname.split("/").pop());
  });
  t.after(async () => {
    if (!t.passed && process.env.S03_SHOTS) {
      t.diagnostic((await page.locator("body").innerText()).slice(0, 500));
      await capture(page, "failure-" + width);
    }
    await browser.close();
    assert.deepEqual(errors, []);
  });
  const response = await page.goto(host + "/agent_s03/");
  assert.equal(response.status(), 200, "S03 workbench must be mounted");
  await page.getByLabel("项目名称").fill("路况演练");
  return {page, dir, catalog, writes};
}

test("只盘点、人工核对材质、排除与取消均不写入正式项目", async t => {
  const {page:p, dir, catalog, writes} = await start(t, 390);
  const file = join(dir, "窄屏".repeat(32) + ".csv");
  await writeFile(file, [header, row, row.replace("沥青","").replace("12000,12100","12100,12200")].join("\n"));
  await p.getByLabel("只盘点").check();
  await capture(p, "mobile-start");
  await load(p, file);
  await click(p, "全量预检");
  await button(p, "确认入库").waitFor();
  await capture(p, "mobile-preview");
  await p.reload();
  await see(p, "请重新预检后再确认。");
  assert.equal(await button(p, "确认入库").count(), 0);
  await click(p, "全量预检");
  await button(p, "确认入库").waitFor();
  await click(p, "问题与步骤");
  await p.getByLabel("第 3 行沥青依据").fill("合成竣工表第 6 页");
  assert.equal(await p.locator("footer button.primary").innerText(), "全量预检");
  await click(p, "确认沥青");
  await see(p, "合成竣工表第 6 页");
  assert.equal(await button(p, "确认入库").count(), 0);
  await click(p, "全量预检");
  await see(p, "新增实测 2");
  await click(p, "返回复核");
  await p.getByLabel("排除原表行号").fill("2");
  await click(p, "排除此行");
  await click(p, "全量预检");
  await see(p, "排除 1");
  await click(p, "取消导入");
  await see(p, "导入已取消");
  assert.deepEqual((await catalog()).projects, []);
  assert.equal(writes.includes("analyze"), false);
  assert.equal(writes.includes("confirm"), false);
  await capture(p, "mobile-cancelled");
});

test("多原件与工作表、采信异值、断线回执、追溯、追加和恢复", async t => {
  const {page:p, dir, catalog, writes} = await start(t);
  const book = join(dir, "初检.xlsx"), supplement = join(dir,"补检.csv"), next = join(dir,"次年.csv");
  execFileSync(python, ["-B","-c", `
import sys
from openpyxl import Workbook
book=Workbook()
book.active.title="封面"
book.active.append(["说明"])
sheet=book.create_sheet("年度评定")
sheet.append(sys.argv[2].split(","))
sheet.append(sys.argv[3].split(","))
sheet.append(["G1","上行",1,12100,12200,2025,"沥青",0])
book.save(sys.argv[1])
`, book, header, row]);
  await writeFile(supplement, [header.replace("标准PCI","破损评分") + ",备注", row.replace(",88",",72") + ",<img onerror=alert(1)>"].join("\n"));
  await writeFile(next, [header, row.replace("2025","2026").replace(",88",",92")].join("\n"));
  await capture(p, "start");
  await load(p, [book, supplement]);
  await see(p, "封面");
  await p.getByRole("navigation").getByRole("button", {name:/补检.csv/}).click();
  await p.getByLabel("采用此表").check();
  await p.getByLabel("破损评分的目标字段").selectOption("pci_standard_t");
  await see(p, "人工核对");
  const rail = p.getByRole("navigation");
  assert.doesNotMatch(await rail.innerText(), /说明页.*0 行/);
  assert.equal(await p.getByText(/未识别到检测指标/).isVisible(), false);
  await see(p, "已人工核对映射");
  assert.match(await p.locator("#details").innerText(), /修改字段与行决定\s*补检.csv/);
  await capture(p, "mapping");
  await click(p, "全量预检");
  await see(p, "冲突 1");
  await capture(p, "conflict");
  await click(p, "采信 88");
  await click(p, "全量预检");
  await see(p, "新增实测 2");
  await capture(p, "preview");
  assert.equal((await catalog()).projects.length, 0);
  // Forward a genuine write, then lose the reply. Never simulate a successful receipt.
  await p.route("**/confirm", async route => {
    const response = await route.fetch();
    assert.equal(response.status(), 200);
    await route.abort("connectionreset");
  }, {times:1});
  await click(p, "确认入库");
  await see(p, "入库回执");
  await p.reload();
  await see(p, "入库回执");
  assert.equal(writes.filter(x => x === "confirm").length, 1);
  assert.ok(writes.includes("analyze"));
  await capture(p, "receipt");
  await click(p, "查询本版实测");
  await see(p, "44.00 分");
  await capture(p, "query");
  await p.getByRole("button",{name:/补检.csv.*H2/}).click();
  await see(p, "<img onerror=alert(1)>");
  assert.equal(await p.locator("dialog img").count(), 0);
  await capture(p, "original");
  await p.keyboard.press("Escape");
  await p.getByText("<img onerror=alert(1)>", {exact:true}).waitFor({state:"detached"});
  await click(p, "查询历史");
  await p.getByRole("button",{name:/回看.*2025/}).click();
  await see(p, "44.00 分");
  await button(p, "单独查询").first().click();
  await see(p, "88.00 分");
  await click(p, "查询实测");
  await see(p, "仅查选定记录");
  assert.equal(await button(p, "单独查询").count(), 1);
  await click(p, "取消单条限定");
  await click(p, "查询实测");
  await see(p, "44.00 分");
  await click(p, "追加资料");
  await load(p, next);
  await click(p, "全量预检");
  await click(p, "确认入库");
  await see(p, "入库回执");
  await click(p, "查询本版实测");
  await see(p, "92.00 分");
  await click(p, "查看版本 1");
  await p.route("**/api/s03/drafts", route => route.abort("connectionreset"), {times:1});
  await click(p, "恢复此版");
  await p.getByRole("alert").filter({hasText:/恢复草稿/}).waitFor();
  assert.equal((await catalog()).projects[0].head, 2);
  assert.equal(await button(p, "确认恢复").count(), 0);
  await click(p, "恢复此版");
  await button(p, "确认恢复").waitFor();
  assert.equal((await catalog()).projects[0].head, 2);
  await capture(p, "restore");
  await click(p, "确认恢复");
  await see(p, "入库回执");
  assert.equal((await catalog()).projects[0].head, 3);
  await click(p, "查询本版实测");
  await see(p, "44.00 分");
  await p.setViewportSize({width:390,height:844});
  await capture(p, "mobile-query");
  await click(p, "项目与工作表");
  await click(p, "查看版本 2");
  await click(p, "查询本版实测");
  await see(p, "92.00 分");
  await click(p, "项目与工作表");
  await click(p, "返回导入页");
  await p.getByLabel("项目名称").waitFor();
});

test("同结构批用保留锁定表，过期后必须重检，失败的确认不记成功", async t => {
  const {page:p, dir, catalog, writes} = await start(t);
  const files = ["待核甲.csv","待核乙.csv","待核丙.csv"].map(name => join(dir,name));
  for (const [index,path] of files.entries()) {
    await writeFile(path, [header.replace("标准PCI","破损评分"), row.replace("上行",["上行","下行","东向"][index])].join("\n"));
  }
  const choose = name => p.getByRole("navigation").getByRole("button", {name}).click();
  await load(p, files);
  await choose(/待核丙/);
  await click(p, "锁定此表");
  await button(p, "解除锁定").waitFor();
  await choose(/待核甲/);
  await p.getByLabel("破损评分的目标字段").selectOption("pci_standard_t");
  await see(p, "已人工核对映射");
  await click(p, "批用到同结构表（1）");
  await choose(/待核丙/);
  assert.equal(await p.getByLabel("破损评分的目标字段").inputValue(), "");
  assert.ok(await p.getByLabel("破损评分的目标字段").isDisabled());
  await choose(/待核乙/);
  assert.equal(await p.getByLabel("破损评分的目标字段").inputValue(), "pci_standard_t");
  await p.getByLabel("采用此表").check();
  await click(p, "全量预检");
  await button(p, "确认入库").waitFor();
  await p.clock.setFixedTime(new Date(Date.now() + 16 * 60 * 1000));
  await click(p, "确认入库");
  await see(p, "请重新预检后再确认。");
  assert.equal(writes.includes("confirm"), false);
  await p.clock.setFixedTime(new Date());
  await click(p, "全量预检");
  await p.route("**/confirm", route => route.abort("connectionreset"), {times:1});
  await click(p, "确认入库");
  await p.getByRole("alert").filter({hasText:"草稿尚未入库"}).waitFor();
  assert.equal((await catalog()).projects.length, 0);
  await click(p, "全量预检");
  await click(p, "确认入库");
  await see(p, "入库回执");
  assert.equal((await catalog()).projects[0].head, 1);
});

test("首次原件和重读均失败时，禁止在旧草稿上改选另一个项目", async t => {
  const {page:p, dir, catalog} = await start(t);
  const path = join(dir,"一段.csv");
  await writeFile(path, [header,row].join("\n"));
  await p.route("**/files?*", route => route.abort("connectionreset"), {times:1});
  await p.route("**/bootstrap", route => route.abort("connectionreset"), {times:1});
  await load(p, path);
  await button(p, "重读正式状态").waitFor();
  const stale = p.locator('select[aria-label="导入到"]:enabled, input[aria-label="选择原始检测表"]:enabled');
  assert.equal(await stale.count(), 0);
  const old = (await catalog()).drafts[0];
  await click(p, "重读正式状态");
  await see(p, "请添加原始检测表");
  await click(p, "返回导入页");
  await p.getByLabel("项目名称").fill("第二个项目");
  const request = p.waitForRequest(r => r.url().includes("/files?"));
  await load(p, path);
  assert.ok(!(await request).url().includes(old.draft_id));
  await click(p, "全量预检");
  await click(p, "确认入库");
  await see(p, "入库回执");
  assert.deepEqual((await catalog()).projects.map(x => x.name), ["第二个项目"]);
});

test("单端表头单位允许补齐，不能选与已知端冲突的单位", async t => {
  const {page:p, dir} = await start(t);
  const path = join(dir, "单端单位.csv");
  await writeFile(path, [header.replace("终点(m)", "终点"), row].join("\n"));
  await load(p, path);
  const unit = p.getByLabel("桩号单位", {exact:true});
  await unit.waitFor();
  assert.ok(await unit.isEnabled());
  assert.equal(await unit.locator('option[value="km"]:not(:disabled)').count(), 0);
  await unit.selectOption("m");
  await click(p, "全量预检");
  await see(p, "新增实测 1");
  await see(p, "有效覆盖 0.1 km");
});

test("键盘改映射后保持原列焦点和可见位置", async t => {
  const {page:p, dir} = await start(t,390);
  const path = join(dir, "连续复核.csv");
  await writeFile(path, [header.replace("标准PCI","破损评分"),row].join("\n"));
  await load(p, path);
  const target = p.getByLabel("破损评分的目标字段");
  await target.focus();
  await target.selectOption("pci_standard_t");
  await see(p, "已人工核对映射");
  assert.equal(await target.evaluate(node => document.activeElement === node), true);
  await p.keyboard.press("Tab");
  assert.ok(await p.getByLabel("排除原表行号").evaluate(node => document.activeElement === node));
});

test("Excel 的空白、未提供、未检测、实测零和非沥青隐藏值各自保留", async t => {
  const {page:p, dir} = await start(t);
  const path = join(dir, "缺测分类.xlsx");
  execFileSync(python, ["-B","-c", `
import sys
from openpyxl import Workbook
book=Workbook()
sheet=book.active
sheet.title="检测"
sheet.append(sys.argv[2].split(","))
for i,score in enumerate([None,"未提供","未检测",0,78.65]):
    sheet.append(["G1","上行",1,12000+i*100,12100+i*100,2025,"水泥" if i==4 else "沥青",score])
book.save(sys.argv[1])
`, path,header]);
  await load(p, path);
  await click(p, "全量预检");
  await see(p, "排除 1");
  assert.doesNotMatch(await p.locator("body").innerText(), /78\.65|H6\s*(空白|未提供)/);
  await click(p, "确认入库");
  await click(p, "查询本版实测");
  await see(p, "0.00 分");
  for (const [cell, expected] of [["H2","空白"],["H3","未提供"],["H4","未检测"],["H5","0"]]) {
    const link = p.getByRole("button", {name:new RegExp("缺测分类.*" + cell)});
    assert.match(await link.innerText(), new RegExp(cell + "\\s+" + expected));
    await link.click();
    const modal = p.getByRole("dialog");
    await modal.waitFor();
    assert.match(await modal.locator(".answer").innerText(), new RegExp("标准PCI\\s+" + expected));
    assert.equal(await modal.locator("tr").filter({hasText:"标准PCI"}).locator("td").last().innerText(), expected);
    await p.keyboard.press("Escape");
  }
});

test("原表身份字段不可解除或改用候选列，评分仍可人工核对", async t => {
  const {page:p, dir} = await start(t);
  const path = join(dir, "身份核对.csv");
  const ids = header + ",管理段,检测批次,检测日期,编号代字,破损评分";
  await writeFile(path, [ids, row + ",甲,A,2025-01-01,2,79", row + ",乙,A,2025-01-01,2,80"].join("\n"));
  await load(p, path);
  const pick = name => p.getByLabel(name + "的目标字段", {exact:true});
  await pick("路线").waitFor();
  for (const key of ["路线","管理段","方向","车道","起点(m)","终点(m)","检测年","检测日期","路面类型","检测批次"]) {
    assert.ok(await pick(key).isDisabled(), key);
    assert.ok(await pick(key).inputValue(), key);
  }
  assert.equal(await pick("编号代字").locator('option[value="lane_code"]:not(:disabled)').count(), 0);
  assert.ok(await pick("标准PCI").isEnabled());
  assert.ok(await pick("破损评分").isEnabled());
  await click(p, "全量预检");
  await see(p, "新增实测 2");
  await see(p, "有效覆盖 0.2 km");
});

test("回看选定成果后追问原表和步骤，其他客户端查数不改变绑定", async t => {
  const {page:p, dir, catalog} = await start(t);
  const path = join(dir, "回看.csv");
  await writeFile(path, [header, row, row.replace("12000,12100","12100,12200").replace(",88",",0")].join("\n"));
  await load(p, path);
  await click(p, "全量预检");
  await click(p, "确认入库");
  await see(p, "入库回执");
  const submit = async (action, question) => {
    if (question) await p.getByLabel("输入问题").fill(question);
    const reply = p.waitForResponse(r => r.url().endsWith("/query"));
    await action();
    const response = await reply;
    assert.equal(response.status(), 200);
    return response.json();
  };
  const query = question => submit(() => click(p, "查询实测"), question);
  const full = await submit(() => click(p, "查询本版实测"));
  await see(p, "44.00 分");
  const one = await submit(() => button(p,"单独查询").last().click());
  await see(p, "0.00 分");
  const {token} = await catalog();
  const endpoint = new URL("/api/s03/projects/" + full.project_id + "/versions/1/query", p.url()).href;
  for (const [selected, competing] of [[full, one], [one, full]]) {
    await click(p, "查询历史");
    // The oldest run of this size is the one opened before any competing reads.
    const name = new RegExp("回看.*2025.*" + selected.count + " 条实测");
    await p.getByRole("button", {name}).last().click();
    await see(p, selected.mean.toFixed(2) + " 分");
    const reply = await p.request.post(endpoint, {data:competing.scope, headers:{"X-S03-Token":token}});
    assert.equal(reply.status(), 200);
    for (const [question, action] of [["原表在哪？","B4"], ["刚才做过哪些操作？","F1"]]) {
      const answer = await query(question);
      assert.equal(answer.run_id, selected.run_id);
      assert.equal(answer.total, selected.total);
      assert.deepEqual(answer.actions, [action]);
      assert.deepEqual(answer.scope, selected.scope);
    }
  }
  await click(p, "取消单条限定");
  const fresh = await query("查询 2025 年 PCI");
  assert.equal(fresh.mean, 44);
  assert.notEqual(fresh.run_id, full.run_id);
  assert.deepEqual(fresh.scope, {year:2025});
});
