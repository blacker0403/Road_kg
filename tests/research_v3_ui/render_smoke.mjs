// Exercise the shipped ES modules against a live, loopback-only instance.
// Optional dependencies belong to the audit runner, never to the deployed page.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { writeFileSync } from 'node:fs';
import { setTimeout as pause } from 'node:timers/promises';

const require = createRequire(import.meta.url);
const url = process.argv[2];
const endpoint = path => new URL('/api/v3_research/' + path, url);
const meta = await (await fetch(endpoint('network_meta'))).json();
const ids = ['strip', 'forecast', 'screening', 'rank', 'plan'];
const report = { renderer: null, checks: [] };
const check = (name, condition) => { assert.ok(condition, name); report.checks.push(name); };
const outputs = process.env.UI_SMOKE_PREVIEW;
let browser;
try {
  const pw = require('playwright');
  browser = await pw.chromium.launch({ headless: true, timeout: 10000 });
} catch {
  report.native_browser = 'unavailable';
}

if (browser) {
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.goto(url);
    await Promise.all(['#rank-chart svg', '#evidence-chart svg', '#forecast-chart svg', '#plan-chart svg']
      .map(selector => page.waitForSelector(selector)));
    check('five views', await page.locator('main svg[role=img]').count() === 4 && await page.locator('#strip').isVisible());
    await page.locator('#unit-list summary').click();
    const stake = await page.locator('#unit-stake').textContent();
    const active = page.locator('tr[aria-selected=true]');
    await active.press(await active.evaluate(el => el.nextElementSibling ? 'ArrowDown' : 'ArrowUp'));
    check('grid navigation', await page.locator('#unit-stake').textContent() !== stake);
    await page.locator('#open-evidence').click();
    check('dialog', await page.locator('dialog').isVisible());
    await page.keyboard.press('Escape');
    check('focus restored', await page.locator('#open-evidence:focus').count() === 1);
    await page.locator('#packages input').first().check();
    await page.waitForFunction(() => document.getElementById('sim-result').textContent.includes('ΣΔU'));
    check('counterfactual', true);
    for (const id of ids) {
      const [file] = await Promise.all([page.waitForEvent('download'), page.locator('#export-'+id).click()]);
      check('SVG ' + id, file.suggestedFilename().endsWith('.svg') && !(await file.failure()));
    }
    await page.locator('#open-ledgers').click();
    await page.waitForSelector('#preview tbody tr');
    check('six previews', await page.locator('[data-ledger]').count() === 6);
    await page.keyboard.press('Escape');
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 940 });
      check('viewport ' + width, await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      if (outputs) await page.screenshot({ path: outputs + '/page-' + width + '.png', fullPage: true });
    }
    check('no page errors', !errors.length);
    report.renderer = 'Playwright Chromium';
  } finally { await browser.close(); }
} else {
  try {
    require.resolve('jsdom');
    require.resolve('@napi-rs/canvas');
  } catch {
    console.log(JSON.stringify({ ...report, status: 'dom_unavailable' }));
    process.exit(0);
  }
  const { JSDOM } = require('jsdom');
  const { createCanvas, GlobalFonts } = require('@napi-rs/canvas');
  if (process.env.UI_SMOKE_FONT) GlobalFonts.registerFromPath(process.env.UI_SMOKE_FONT, 'PingFang SC');
  const w = new JSDOM(await (await fetch(url)).text(), { url, pretendToBeVisual: true, runScripts: 'outside-only' }).window;
  Object.assign(globalThis, { window: w, document: w.document, location: w.location, Option: w.Option,
    ResizeObserver: class { observe() {} } });
  const $ = id => document.getElementById(id);
  const tick = async condition => {
    for (let i = 0; i < 300; i++) { if (condition()) return; await pause(30); }
    throw Error('Timed out: ' + $('notice').textContent + ' / ' + String(condition));
  };
  const event = (el, type) => el.dispatchEvent(new w.Event(type, { bubbles: true }));
  const key = (el, key, shiftKey = false) => el.dispatchEvent(new w.KeyboardEvent('keydown', { key, shiftKey, bubbles: true, cancelable: true }));
  const raster = createCanvas(1240, 268);
  $('strip').getBoundingClientRect = () => ({ width: 1240, left: 0, top: 0 });
  w.HTMLCanvasElement.prototype.getContext = function () {
    return this.id === 'strip' ? raster.getContext('2d') : createCanvas(400, 200).getContext('2d');
  };
  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  w.HTMLDialogElement.prototype.close = function () { this.open = false; event(this, 'close'); };
  w.HTMLElement.prototype.scrollIntoView = function () {};
  const blobs = [];
  URL.createObjectURL = blob => { blobs.push(blob); return 'blob:local'; };
  w.HTMLAnchorElement.prototype.click = () => {};
  const failures = [];
  w.addEventListener('error', e => failures.push(e.message));
  await import('../../app/research_v2/js/main.js');
  await tick(() => $('rank-chart').firstElementChild && $('evidence-chart').firstElementChild && $('plan-chart').firstElementChild);
  check('all charts render', document.querySelectorAll('main svg[role=img]').length === 4 && raster.toBuffer('image/png').length > 1000);
  check('network-driven controls', $('route').options.length === meta.routes.length
    && $('packages').querySelectorAll('input').length === meta.test_packages.length
    && $('regime').options.length === meta.weight_regimes.length
    && $('quick-budget').value === String(meta.default_budget_yuan));
  check('20 dots per available series', [20, 40].includes($('forecast-chart').querySelectorAll('circle').length - 5));
  check('grid selection', document.querySelectorAll('tr[aria-selected=true]').length === 1);
  for (const id of ids) {
    $('export-'+id).click();
    const xml = await blobs.at(-1).text();
    const doc = new w.DOMParser().parseFromString(xml, 'image/svg+xml');
    check('SVG ' + id, doc.documentElement.localName === 'svg' && !doc.querySelector('parsererror, image')
      && !/NaN|undefined|Infinity/.test(xml) && doc.querySelectorAll('text').length > 2);
    if (outputs) writeFileSync(outputs + '/' + id + '.svg', xml);
  }
  check('five downloads', blobs.length === ids.length);
  let axe;
  try { axe = require('axe-core'); } catch {}
  if (axe) {
    w.eval(axe.source);
    const tests = await w.axe.run(w.document, { runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'],
      rules: { 'color-contrast': { enabled: false } } });
    assert.deepEqual(Array.from(tests.violations, v => [v.id, ...v.nodes.slice(0, 3).map(n => n.target)]), []);
    report.axe = { version: axe.version, passed: tests.passes.length, incomplete: tests.incomplete.map(r => r.id),
      violations: tests.violations.length, color_contrast: 'audited separately' };
    check('axe DOM checks', !tests.violations.length);
  }
  if (outputs) writeFileSync(outputs + '/strip.png', raster.toBuffer('image/png'));
  const grid = document.querySelector('tr[aria-selected=true]');
  const before = $('unit-stake').textContent;
  key(grid, grid.nextElementSibling ? 'ArrowDown' : 'ArrowUp');
  await tick(() => !$('open-evidence').disabled);
  check('selection linked', before !== $('unit-stake').textContent && grid.getAttribute('aria-selected') === 'false');
  const bounds = $('strip').getAttribute('aria-label');
  $('zoom-in').click();
  check('zoom', bounds !== $('strip').getAttribute('aria-label'));
  $('open-evidence').focus(); $('open-evidence').click();
  check('modal entry', $('drawer').open && document.activeElement === $('close-drawer') && $('drawer-body').querySelector('code'));
  key($('close-drawer'), 'Tab', true);
  const last = document.activeElement;
  key(last, 'Tab');
  check('Tab cycles', document.activeElement === $('close-drawer'));
  key($('close-drawer'), 'Escape');
  check('Escape restores focus', !$('drawer').open && document.activeElement === $('open-evidence'));
  $('packages').querySelector('input').click();
  await tick(() => $('sim-result').textContent.includes('ΣΔU'));
  check('counterfactual', $('evidence-chart').querySelector('svg').getAttribute('aria-label').includes('反事实'));
  $('assume-pass').click();
  await tick(() => !$('sim-details').hidden && !$('export-screening').disabled);
  $('export-screening').click();
  check('counterfactual export', (await blobs.at(-1).text()).includes('假设未通过'));
  $('packages').querySelector('input').click();
  check('observed state restored', $('sim-details').hidden && $('sim-result').textContent.includes('原始证据'));
  const oldPlot = $('plan-chart').firstElementChild;
  $('budget').value = '0'; event($('budget'), 'input');
  await tick(() => $('plan-chart').firstElementChild !== oldPlot);
  check('discrete budget control', $('quick-budget').selectedIndex === 0 &&
    meta.budget_grid_yuan.includes(Number($('quick-budget').value)));
  if ($('cap').options.length > 1) {
    $('cap').selectedIndex = 0; event($('cap'), 'change');
    await tick(() => $('comparison').hidden);
    const allowed = meta.plan_nodes.filter(p => p.gap_mode === $('gap').value && p.route_cap === Number($('cap').value));
    check('cap restricts nodes and hides unmatched comparisons', allowed.length === $('quick-budget').options.length
      && $('plan-chart').textContent.includes('未归档'));
    $('cap').selectedIndex = $('cap').options.length - 1; event($('cap'), 'change');
    await tick(() => !$('comparison').hidden);
  }
  const oldGap = $('gap').value, oldGrid = $('unit-grid').tBodies[0].firstElementChild;
  $('gap').selectedIndex = ($('gap').selectedIndex + 1) % $('gap').options.length; event($('gap'), 'change');
  await tick(() => oldGrid !== $('unit-grid').tBodies[0].firstElementChild);
  check('gap mode linked to grid', oldGap !== $('gap').value && $('strategy-table').querySelectorAll('tbody tr').length > 1);
  $('rank-unit').selectedIndex = $('rank-unit').options.length-1; event($('rank-unit'), 'change');
  $('rank-range').selectedIndex = $('rank-range').options.length-1; event($('rank-range'), 'change');
  check('last candidate and complete matrix', $('rank-chart').querySelector('[data-rank="' + $('rank-unit').value + '"]')
    && $('rank-values').querySelectorAll('tbody tr').length === meta.ranking_count);
  const oldRank = $('rank-chart').firstElementChild;
  $('regime').selectedIndex = $('regime').options.length-1; event($('regime'), 'change');
  await tick(() => oldRank !== $('rank-chart').firstElementChild);
  check('weight switch', $('rank-unit').selectedIndex === 0);
  $('scenario').selectedIndex = 1; event($('scenario'), 'change');
  await tick(() => /重算|待复测/.test($('rank-basis').textContent));
  check('anomaly isolation', true);
  const prevRow = document.querySelector('tr[aria-selected=true]');
  $('locate-rank').click();
  await tick(() => prevRow !== document.querySelector('tr[aria-selected=true]') && !$('open-evidence').disabled);
  check('rank locates selected corridor', document.activeElement === $('strip')
    && $('rank-unit').selectedOptions[0].textContent.includes($('unit-stake').textContent.split(' – ')[0]));
  for (const route of meta.routes) {
    const target = endpoint('strip_map');
    target.searchParams.set('route_id', route.route_id);
    const { units } = await (await fetch(target)).json();
    const warned = units.find(u => u.ood_warning_level && !['NORMAL', 'UNKNOWN'].includes(u.ood_warning_level));
    if (!warned) continue;
    const prior = $('unit-grid').tBodies[0].firstElementChild;
    $('route').value = route.route_id; event($('route'), 'change');
    $('direction').value = warned.direction; event($('direction'), 'change');
    $('lane').value = warned.lane; event($('lane'), 'change');
    await tick(() => prior !== $('unit-grid').tBodies[0].firstElementChild);
    const index = units.filter(u => u.lane === warned.lane && u.direction === warned.direction).findIndex(u => u.segment_id === warned.segment_id);
    $('unit-grid').tBodies[0].rows[index].click();
    await tick(() => !$('open-evidence').disabled);
    check('route switch and OOD warning', $('ood').classList.contains('warn'));
    if (warned.input_mode === 'pci_fallback') check('no imputed PQI', $('forecast-chart').textContent.includes('仅有 PCI'));
    break;
  }
  $('open-ledgers').click();
  await tick(() => $('preview')?.querySelector('tbody tr'));
  const buttons = [...document.querySelectorAll('[data-ledger]')];
  check('six ledgers', buttons.length === 6);
  for (const button of buttons) {
    button.click();
    await tick(() => button.getAttribute('aria-pressed') === 'true' && $('preview').querySelector('tbody tr'));
  }
  if ($('sheet')) {
    check('workbook preview', $('sheet').options.length > 1);
    const previous = $('sheet');
    $('sheet').selectedIndex = $('sheet').options.length-1; event($('sheet'), 'change');
    await tick(() => previous !== $('sheet'));
    check('workbook switch', $('sheet').value === previous.value);
    if (!$('next-page').disabled) {
      $('next-page').click();
      await tick(() => !$('prev-page').disabled);
      check('ledger paging', $('preview').querySelector('tbody tr'));
    }
  }
  key($('close-drawer'), 'Escape');
  check('no UI errors', !failures.length && !$('notice').textContent);
  report.renderer = 'jsdom + native Canvas (dialog shim, no layout engine)';
  w.close();
}
console.log(JSON.stringify(report));
