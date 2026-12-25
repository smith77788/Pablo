import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const kind = process.argv[2];
assert(['bot', 'channel'].includes(kind));
const output = mkdtempSync(path.join(os.tmpdir(), 'infr-factory-picker-'));
const fixtures = [
  {id: 11, first_name: 'Есть место', is_active: true, acc_status: 'ok', has_session: true, bots_owned: 19},
  {id: 12, first_name: 'Лимит ботов', is_active: true, acc_status: 'ok', has_session: true, bots_owned: 20},
  {id: 13, first_name: 'Заморозка', is_active: true, acc_status: 'frozen', has_session: true, bots_owned: 1},
  {id: 14, first_name: 'Нет авторизации', is_active: true, acc_status: 'ok', has_session: false, bots_owned: 1},
  {id: 15, first_name: 'Неактивен', is_active: false, acc_status: 'ok', has_session: true, bots_owned: 1},
];
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320, 390]) {
    const page = await browser.newPage({viewport: {width, height: 844}, isMobile: true, hasTouch: true, serviceWorkers: 'block'});
    const apiReads = [], blockedWrites = [], errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => {
      if (!error.message.includes("Service worker is disabled because the context is sandboxed")) errors.push(error.message);
    });
    let mode = 'unavailable';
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
        if (mode === 'unavailable') return route.fulfill({status: 503, json: {error: 'Аккаунты временно недоступны'}});
        return route.fulfill({json: {accounts: mode === 'empty' ? [] : fixtures}});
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
    const openPicker = async () => {
      // «Разделы» открываются пятью сценариями; плитка каталога — за «Все разделы».
      if (await page.locator('#s-more.focus').count()) await page.locator('#moreAllToggle').click();
      await page.locator('.mgmt-tile[onclick="openFactory()"]').click();
      const studio = page.locator('#mo-factory-studio');
      await studio.locator('input[name="resource"][value="' + kind + '"]').check();
      await studio.locator('button[type=submit]').click();
    };
    await openPicker();
    const screen = page.locator(kind === 'bot' ? '#s-botfactory.show' : '#s-chanfactory.show');
    const host = screen.locator(kind === 'bot' ? '#bfAccts' : '#cfAccts');
    const box = id => host.locator('input[value="' + id + '"]');
    const retry = host.getByRole('button', {name: /Повторить/});
    await retry.waitFor();
    assert.match(await host.innerText(), /недоступны|недоступен/);
    assert.equal(await host.locator('input').count(), 0);
    mode = 'normal';
    await retry.click();
    await box(11).waitFor();
    assert(apiReads.includes('?filter=active&limit=200'), JSON.stringify(apiReads));
    assert.equal(await box(15).count(), 0);
    assert.equal(await box(13).isDisabled(), true);
    assert.equal(await box(14).isDisabled(), true);
    assert.match(await box(14).locator('..').innerText(), /Нет сессии/);
    assert.equal(await box(12).isDisabled(), kind === 'bot');
    if (kind === 'bot') {
      assert.match(await box(11).locator('..').innerText(), /Мест по текущему списку: 1/);
      assert.match(await box(12).locator('..').innerText(), /Достигнут лимит/);
    }
    const selected = () => host.locator('input:checked').evaluateAll(nodes => nodes.map(node => Number(node.value)));
    const all = screen.getByRole('button', {name: 'Выбрать все', exact: true});
    const clear = screen.locator('button[onclick$="AccAll(false)"]');
    assert.deepEqual(await selected(), []);
    await all.focus();
    await page.keyboard.press('Enter');
    assert.deepEqual(await selected(), kind === 'bot' ? [11] : [11, 12]);
    assert.match(await clear.innerText(), /Очистить/);
    await clear.click();
    assert.deepEqual(await selected(), []);
    await page.evaluate(() => back());
    mode = 'empty';
    await openPicker();
    await host.getByText('Нет активных аккаунтов', {exact: true}).waitFor();
    assert.equal(await host.locator('input').count(), 0);
    assert.equal(await page.evaluate(() => !!window.fixtureConfirmed), false);
    assert.deepEqual(errors, []);
    assert.deepEqual(blockedWrites, []);
    console.log(width + 'px ' + kind + ': выбраны только доступные · 0 записей');
    await page.close();
  }
} finally {
  await browser?.close();
  rmSync(output, {recursive: true, force: true});
}
