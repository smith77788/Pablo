// Runs genuine Mini App rendering in Chromium against a deterministic EventSource.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {pathToFileURL} from 'node:url';

const {chromium} = await import(process.env.PLAYWRIGHT_JS
  ? pathToFileURL(process.env.PLAYWRIGHT_JS).href : 'playwright');
const html = readFileSync(new URL('../../mini_app/index.html', import.meta.url), 'utf8');
const markup = html.slice(html.indexOf('<!-- Operation Progress -->'), html.indexOf('<div id="summaryWrap"'));
const stream = html.slice(html.indexOf('let _sseRetry = 0;'), html.indexOf('// Итог завершённой операции прямо в мини-аппе.'));
const render = html.slice(html.indexOf('let _hadOpProgress = false;'), html.indexOf('// ── SVG-иконки (line-style'));
const browser = await chromium.launch({headless: true, executablePath: process.env.CHROME_BIN,
  args: ['--no-sandbox']});
try {
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  const failures = [];
  page.on('pageerror', error => failures.push(error.message));
  await page.setContent(markup + '<span data-op-cnt="12"></span>');
  await page.addScriptTag({content: `
    let SSE = null;
    let tickets = 0, refreshes = 0, completions = 0;
    const sources = [];
    async function urlTicket() { tickets++; return 'fixture'; }
    function esc(s) { return s; }
    function num(n) { return String(n); }
    function loadNextActions() { refreshes++; }
    function renderFrequent() { refreshes++; }
    function loadOnboarding() { refreshes++; }
    function queueOpComplete() { completions++; }
    window.EventSource = class {
      constructor() { this.listeners = {}; sources.push(this); }
      addEventListener(name, fn) { this.listeners[name] = fn; }
      close() {}
      emit(payload) {
        const name = payload.unavailable ? 'op_progress_unavailable' : 'op_progress';
        this.listeners[name]?.({data: JSON.stringify(payload)});
      }
    };
  ` + stream + render});
  await page.evaluate(() => openSSE());
  const banner = page.getByRole('status');
  const panel = page.locator('#opProgress');
  const row = page.locator('[data-op-cnt="12"]');
  const emit = payload => page.evaluate(data => sources.at(-1).emit(data), payload);
  const healthy = {items: [{id: 12, label: 'Fixture', total: 7, done: 3, pct: 42}]};
  await emit({unavailable: true});
  assert.equal(await banner.isVisible(), true, 'initial failure is visible without previous progress');
  assert.equal(await panel.isVisible(), false);
  await emit(healthy);
  assert.equal(await banner.isVisible(), false);
  assert.match(await panel.innerText(), /3 из 7/);
  assert.equal(await row.innerText(), '3/7');
  await emit({unavailable: true});
  assert.equal(await banner.isVisible(), true);
  assert.match(await banner.innerText(), /последние известные данные/i);
  assert.match(await panel.innerText(), /3 из 7/, 'known progress persists during failure');
  assert.equal(await row.innerText(), '3/7');
  assert.deepEqual(await page.evaluate(() => [tickets, refreshes, completions]), [1, 0, 0]);
  await emit(healthy);  // identical progress must still clear unavailable
  assert.equal(await banner.isVisible(), false);
  assert.match(await panel.innerText(), /3 из 7/);
  await emit({items: []}); // verified empty (not a completion event)
  assert.equal(await panel.isVisible(), false);
  assert.equal(await banner.isVisible(), false);
  assert.deepEqual(await page.evaluate(() => [tickets, refreshes, completions]), [1, 3, 0]);
  await page.evaluate(async () => {
    await openSSE();
    sources[0].emit({unavailable: true});
  });
  assert.equal(await banner.isVisible(), false, 'obsolete stream cannot change freshness');
  assert.deepEqual(failures, []);
  console.log('Chromium: initial failure, stale counts, same-stream recovery, verified empty and obsolete failure');
} finally {
  await browser.close();
}
