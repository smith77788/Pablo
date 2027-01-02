import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const output = mkdtempSync(path.join(os.tmpdir(), 'infr-bot-factory-scope-'));
const widths = process.argv[2] ? [Number(process.argv[2])] : [320, 390];
assert(widths.every(width => [320, 390].includes(width)));
const fixtureRows = Array.from({length: 200}, (_, i) => ({
  id: i + 1, first_name: 'Тест ' + (i + 1), is_active: true,
  acc_status: 'ok', has_session: true, bots_owned: i === 199 ? 20 : 0,
}));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const width of widths) {
    const page = await browser.newPage({viewport: {width, height: 844}, isMobile: true, hasTouch: true, serviceWorkers: 'block'});
    const apiReads = [], blockedWrites = [], errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => {
      if (!error.message.includes("Service worker is disabled because the context is sandboxed")) errors.push(error.message);
    });
    let mode = 'partial', releaseOld;
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== 'http://localhost') return route.abort();
      if (url.pathname === '/miniapp/telegram-web-app.js') {
        return route.fulfill({contentType: 'application/javascript', body: ''});
      }
      if (req.method() === 'POST' && url.pathname === '/api/miniapp/auth') {
        return route.fulfill({json: {token: 'fixture-read-only', user_id: 1}});
      }
      // Deny both shell startup requests, which are unrelated to the picker.
      if (req.method() === 'POST' && ['/api/miniapp/url_ticket', '/api/miniapp/organism/pending_open'].includes(url.pathname)) {
        return route.abort();
      }
      if (req.method() !== 'GET') {
        blockedWrites.push([req.method(), url.pathname]);
        return route.abort();
      }
      const p = url.pathname;
      if (p === '/api/miniapp/accounts') {
        apiReads.push(url.search);
        const thisRead = mode;
        if (thisRead === 'late') await new Promise(resolve => { releaseOld = resolve; });
        if (thisRead === 'unavailable') return route.fulfill({status: 503, json: {error: 'Аккаунты временно недоступны'}});
        const partial = ['partial', 'unknown', 'emptyPartial', 'late'].includes(thisRead);
        const accounts = thisRead.startsWith('empty') ? [] : partial || thisRead === 'unknownAtCap' || thisRead === 'exactCap' ? fixtureRows : fixtureRows.slice(0, 2);
        const filtered_total = thisRead === 'unknown' ? 'invalid' : thisRead === 'unknownAtCap' ? 0 : partial ? 235 : accounts.length;
        return route.fulfill({json: {accounts, page: {has_more: partial, filtered_total}}});
      }
      if (p.startsWith('/api/')) return route.fulfill({json: {ok: true}});
      if (!p.startsWith('/miniapp/')) return route.abort();
      const filename = path.resolve(output, p.slice('/miniapp/'.length) || 'index.html');
      if (!filename.startsWith(output + path.sep) || !existsSync(filename)) return route.fulfill({status: 404});
      const types = {'.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css'};
      return route.fulfill({path: filename, contentType: types[path.extname(filename)]});
    });
    await page.addInitScript(() => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData: 'offline-fixture', initDataUnsafe: {user: {id: 1, first_name: 'Test'}}, colorScheme: 'dark',
        themeParams: {}, platform: 'android', version: '8.0', ready: noop, expand: noop, onEvent: noop, offEvent: noop,
        setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        showConfirm: () => { window.fixtureConfirmed = true; },
        HapticFeedback: {impactOccurred: noop}, BackButton: {show: noop, hide: noop, onClick: noop}};
      Object.defineProperty(window, 'Telegram', {get: () => ({WebApp: wa}), set: noop});
    });
    await page.goto('http://localhost/miniapp/');
    await page.addStyleTag({content: '*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.waitForFunction(() => window.loadSummary?.request > 0 && !window.loadSummary.pending);
    await page.evaluate(() => goTab('more'));
    // «Разделы» открываются пятью сценариями; плитка каталога — за «Все разделы».
    if (await page.locator('#s-more.focus').count()) await page.locator('#moreAllToggle').click();
    await page.locator('.mgmt-tile[onclick="openFactory()"]').click();
    const studio = page.locator('#mo-factory-studio');
    await studio.locator('input[name="resource"][value="bot"]').check();
    await studio.locator('button[type=submit]').click();
    const screen = page.locator('#s-botfactory.show');
    const host = screen.locator('#bfAccts');
    const rows = host.locator('input.ca-acc-cb');
    const hint = host.getByRole('status');
    const set = async next => { mode = next; await page.evaluate(() => openBotFactory()); };
    await rows.first().waitFor();
    assert.equal(await rows.count(), 200);
    assert.equal(await hint.count(), 1, 'partial picker must explain which accounts the button covers');
    assert.match(await hint.innerText(), /200 из 235/);
    assert.match(await hint.innerText(), /только.*списк/);
    assert.equal(await screen.getByRole('button', {name: 'Выбрать все', exact: true}).isVisible(), true);
    await screen.getByRole('button', {name: 'Выбрать все', exact: true}).click();
    assert.equal(await host.locator('input:disabled:checked').count(), 0);
    assert.equal(await host.locator('input:checked').count(), 199);
    await screen.locator('button[onclick="bfAccAll(false)"]').click();
    assert.equal(await host.locator('input:checked').count(), 0);

    await set('unknown');
    assert.match(await hint.innerText(), /Список неполный/);
    assert.doesNotMatch(await hint.innerText(), /235|invalid/);
    await set('unknownAtCap');
    assert.match(await hint.innerText(), /Полнота списка не подтверждена/);
    assert.equal(await rows.count(), 200);
    await set('exactCap');
    assert.equal(await hint.count(), 0);
    assert.equal(await rows.count(), 200);
    await set('emptyPartial');
    assert.equal(await rows.count(), 0);
    assert.match(await hint.innerText(), /Список неполный/);
    assert.doesNotMatch(await host.innerText(), /Нет активных аккаунтов/);
    await set('full');
    assert.equal(await rows.count(), 2);
    assert.equal(await hint.count(), 0);
    await set('empty');
    assert.equal(await host.getByText('Нет активных аккаунтов', {exact:true}).count(), 1);
    assert.equal(await hint.count(), 0);
    await set('unavailable');
    assert.equal(await hint.count(), 0);
    const retry = host.getByRole('button', {name: /Повторить/});
    await retry.waitFor();
    mode = 'full';
    await retry.click();
    await rows.first().waitFor();
    assert.equal(await rows.count(), 2);

    mode = 'late';
    const reached = page.waitForRequest(req => req.url().includes('/api/miniapp/accounts?filter=active&limit=200'));
    await page.evaluate(() => { void openBotFactory(); });
    const oldRequest = await reached;
    await host.locator('.spin-wrap').waitFor();
    assert.equal(await hint.count(), 0);
    await set('full');
    assert.equal(typeof releaseOld, 'function');
    const oldResponse = page.waitForResponse(response => response.request() === oldRequest);
    releaseOld();
    await oldResponse;
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await rows.count(), 2);
    assert.equal(await hint.count(), 0);
    assert(apiReads.every(q => q === '?filter=active&limit=200'), JSON.stringify(apiReads));
    assert.equal(await page.evaluate(() => !!window.fixtureConfirmed), false);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    assert.deepEqual(errors, []);
    assert.deepEqual(blockedWrites, []);
    console.log(width + 'px: неполный список виден; запрос и выбор не расширены · 0 записей');
    await page.close();
  }
} finally {
  await browser?.close();
  rmSync(output, {recursive: true, force: true});
}
