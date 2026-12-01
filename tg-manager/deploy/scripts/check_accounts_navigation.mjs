// Регресс: ответ «Пульса парка» не должен переключать экран или прятать меню.
// Запуск: node deploy/scripts/check_accounts_navigation.mjs
// Проверяется настоящая minified+lazy сборка; Telegram и API полностью локальные.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'accounts-navigation-'));
execFileSync(process.env.PYTHON || 'python3', ['-m', 'services.miniapp_lazy', dir], { cwd: root });
assert.match(fs.readFileSync(path.join(dir, 'index.html'), 'utf8'), /__lazyLoadAll/);
const empty = { ok: true, accounts: [], bots: [], channels: [], items: [], rows: [],
  stats: {}, total: 0, count: 0, suggestions: [], steps: [], recent_activity: [], sessions: [] };
const row = { id: 1, name: 'Проверочный аккаунт', state: 'ready', state_label: 'Готов',
  reason: 'Готов к действиям', hint: 'Проверочная подсказка' };
let pending = [];
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname.startsWith('/api/')) {
    if (url.pathname === '/api/miniapp/fleet/pulse') { pending.push(res); return; }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify(url.pathname === '/api/miniapp/account/1'
      ? { ...empty, account: { id: 1, first_name: 'Проверочный аккаунт', is_active: true } } : empty));
  }
  let rel = url.pathname.replace(/^\/miniapp\/?/, '');
  if (!rel) rel = 'index.html';
  const file = path.resolve(dir, rel);
  if (!file.startsWith(dir + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    res.writeHead(404); return res.end();
  }
  res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'application/javascript'
    : file.endsWith('.css') ? 'text/css' : 'text/html', 'Cache-Control': 'no-store' });
  res.end(fs.readFileSync(file));
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  for (const scenario of ['empty', 'rows', 'error', 'late-tab', 'late-detail']) {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => new URL(route.request().url()).hostname === '127.0.0.1'
      ? route.continue() : route.abort());
    await page.addInitScript(() => {
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = { initData: 'stub', initDataUnsafe: { user: { id: 1, first_name: 'Тест' } },
        colorScheme: 'dark', themeParams: {}, platform: 'android', version: '8.0',
        isVersionAtLeast: () => true, ready: noop, expand: noop, onEvent: noop, offEvent: noop,
        setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        HapticFeedback: { impactOccurred: noop, notificationOccurred: noop, selectionChanged: noop },
        BackButton: { show: noop, hide: noop, onClick: noop, offClick: noop } };
      const telegram = {};
      Object.defineProperty(telegram, 'WebApp', { get: () => wa, set: noop, configurable: true });
      Object.defineProperty(window, 'Telegram', { get: () => telegram, set: noop, configurable: true });
      try { localStorage.setItem('infragram_session_token', 'stub'); } catch (_) {}
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
    await page.waitForFunction(() => window.loadHome?.lastData).catch(error => {
      console.error(JSON.stringify({ errors })); throw error;
    });
    await page.locator('#t-accounts').click();
    await page.waitForFunction(() => document.getElementById('fpList'));
    // Ответ намеренно задержан до ухода пользователя в другой раздел/карточку.
    if (scenario === 'late-tab') await page.locator('#t-more').click();
    if (scenario === 'late-detail') await page.evaluate(() => openAccount(1));
    const before = await page.evaluate(() => ({ shown: [...document.querySelectorAll('.screen.show')].map(x => x.id),
      stack: [...STACK], tab: getComputedStyle(document.getElementById('tabbar')).display }));
    assert.equal(pending.length, 1, 'Пульс должен запрашиваться при входе в Аккаунты');
    const response = pending.shift();
    response.writeHead(scenario === 'error' ? 503 : 200, { 'Content-Type': 'application/json' });
    response.end(JSON.stringify(scenario === 'error' ? { error: 'Проверочная ошибка' }
      : { items: scenario === 'empty' ? [] : [row], total: scenario === 'empty' ? 0 : 2,
        summary: { ready: scenario === 'empty' ? 0 : 2 }, limited: 1 }));
    await page.waitForTimeout(500);
    const after = await page.evaluate(() => ({ shown: [...document.querySelectorAll('.screen.show')].map(x => x.id),
      stack: [...STACK], tab: getComputedStyle(document.getElementById('tabbar')).display }));
    console.log(JSON.stringify({ scenario, before, after, errors }));
    if (process.env.ACCOUNTS_NAV_SCREENSHOTS) {
      fs.mkdirSync(process.env.ACCOUNTS_NAV_SCREENSHOTS, { recursive: true });
      await page.screenshot({ path: path.join(process.env.ACCOUNTS_NAV_SCREENSHOTS, scenario + '.png') });
    }
    assert.deepEqual(after, before, `${scenario}: ответ пульса изменил навигацию`);
    assert.equal(errors.length, 0, `${scenario}: ошибки JavaScript`);
    assert.deepEqual(await page.evaluate(() => {
      const anchor = document.getElementById('accSurvival');
      return [anchor.nextElementSibling.textContent, anchor.nextElementSibling.nextElementSibling.id,
        anchor.nextElementSibling.nextElementSibling.nextElementSibling.id];
    }), ['💓 Пульс паркаОбновить', 'fpStats', 'fpList'], 'Порядок: заголовок, сводка, список');
    if (scenario === 'empty') assert.match(await page.locator('#fpList').innerText(), /Аккаунтов нет/);
    else if (scenario === 'error') assert.ok((await page.locator('#fpList').innerText()).length > 0);
    else {
      assert.match(await page.locator('#fpList').innerText(), /Готов к действиям/);
      assert.match(await page.locator('#fpList').innerText(), /Проверочная подсказка/);
      assert.match(await page.locator('#fpStats').innerText(), /Возьмут операции/);
      assert.match(await page.locator('#fpList').innerText(), /ещё/i);
    }
    if (scenario === 'late-detail') {
      await page.evaluate(() => back());
      await page.waitForFunction(() => document.querySelector('.screen.show')?.id === 's-accounts');
      assert.equal(await page.locator('#tabbar').isVisible(), true);
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1);
    assert.equal(overflow, false, `${scenario}: горизонтальное переполнение`);
    await context.close();
  }
} finally {
  await browser.close();
  server.close();
  fs.rmSync(dir, { recursive: true, force: true });
}
