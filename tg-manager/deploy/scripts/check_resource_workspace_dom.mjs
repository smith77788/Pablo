// Exercise compact cards against the production lazy build, without real network.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infragram-resource-home-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320, 'dark'], [390, 'light']]) {
    const page = await browser.newPage({ viewport: { width, height: 820 }, serviceWorkers: 'block' });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.setDefaultTimeout(8000);
    let releaseOld, oldStarted;
    const oldGate = new Promise(resolve => { releaseOld = resolve; });
    const oldRequested = new Promise(resolve => { oldStarted = resolve; });
    const bot = { bot_id: 21, username: 'demo_fixture', first_name: 'Демо', is_active: true };
    const op = { id: 54, label: 'Проверка', status: 'done', total_items: 1, done_items: 1 };
    const account = { id: 32, first_name: 'Новый профиль', is_active: true, acc_status: 'active', trust_score: 71 };
    await page.route('**/*', async route => {
      const url = new URL(route.request().url()), p = url.pathname;
      if (url.hostname !== 'compact.test') return route.abort();
      if (p.endsWith('/telegram-web-app.js')) return route.fulfill({ contentType: 'application/javascript', body: '' });
      if (p === '/api/miniapp/auth') return route.fulfill({ json: { token: 'stub', user_id: 1 } });
      if (p === '/api/miniapp/bots') return route.fulfill({ json: { bots: [bot], total: 1 } });
      if (p === '/api/miniapp/bot/21') return route.fulfill({ json: {
        bot, total_subscribers: 3, active_subscribers: 2, active_funnels: 0, auto_replies: 0,
      } });
      if (p === '/api/miniapp/channel/-10042') return route.fulfill({ json: {
        channel: { channel_id: -10042, title: 'Редакционный чат', username: 'fixture_chat', type: 'supergroup', role: 'member' },
        recent_ops: [op],
      } });
      if (p === '/api/miniapp/account/31') {
        oldStarted();
        await oldGate;
        return route.fulfill({ json: { account: { ...account, id: 31, first_name: 'Старый профиль' } } });
      }
      if (p === '/api/miniapp/account/32') return route.fulfill({ json: {
        account, capabilities: { can_invite: false }, recent_ops: [op], security: { foreign_sessions: 1, has_2fa: true },
      } });
      if (p.startsWith('/api/')) return route.fulfill({ json: { ok: true, items: [], total: 0, risk_score: 8, recent_activity: [] } });
      const name = p.replace(/^\/miniapp\//, '') || 'index.html';
      const file = path.resolve(output, name);
      if (!file.startsWith(output + path.sep) || !fs.existsSync(file)) return route.fulfill({ status: 404 });
      const types = { '.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css' };
      return route.fulfill({ path: file, contentType: types[path.extname(file)] });
    });
    await page.addInitScript(colorScheme => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = { initData: 'stub', initDataUnsafe: { user: { id: 1, first_name: 'Test' } },
        colorScheme, themeParams: {}, platform: 'android', version: '8.0', ready: noop, expand: noop,
        onEvent: noop, offEvent: noop, setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        HapticFeedback: { impactOccurred: noop, notificationOccurred: noop },
        BackButton: { show: noop, hide: noop, onClick: noop } };
      Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: wa }), set: noop });
      localStorage.setItem('infragram_session_token', 'stub');
    }, theme);
    await page.goto('http://compact.test/miniapp/');
    await page.addStyleTag({ content:'*,*::before,*::after{animation:none!important;transition:none!important}' });

    const home = page.locator('#s-home');
    assert.equal(await home.locator('.qa-grid').first().getByRole('button').count(), 4);
    assert.equal(await page.locator('#kpiScroll').isVisible(), false);
    await page.getByText('Ресурсы и журнал событий', { exact: true }).click();
    assert.equal(await page.locator('#kpiScroll').isVisible(), true);
    await home.locator('.qa-grid').first().getByRole('button', { name: 'Боты' }).click();
    await page.locator('#s-bots.show').waitFor();
    await page.evaluate(() => openBot(21));
    const botCard = page.locator('#bd-body');
    await botCard.getByRole('button', { name: 'Входящие' }).waitFor();
    const delBot = botCard.getByRole('button', { name: 'Удалить бота', includeHidden: true });
    assert.equal(await delBot.isVisible(), false);
    await botCard.locator('summary').filter({ hasText: 'Управление ботом' }).focus();
    await page.keyboard.press('Enter');
    assert.equal(await delBot.isVisible(), true);

    await page.evaluate(() => openChannel(-10042));
    const channel = page.locator('#chd-body');
    await channel.getByText('Редакционный чат', { exact: true }).waitFor();
    assert.equal(await channel.getByRole('button', { name: 'Настройки' }).count(), 0);
    assert.equal(await channel.locator('#chdAutoposts').count(), 1);
    await channel.getByText('Очистка и удаление', { exact: true }).click();
    await channel.getByRole('button', { name: 'Покинуть' }).waitFor();
    assert.equal(await channel.getByRole('button', { name: 'Удалить в Telegram', includeHidden: true }).count(), 0);
    await channel.getByText('Журнал ресурса', { exact: true }).click();
    await channel.getByRole('button', { name: 'Открыть операцию' }).waitFor();
    assert.equal(await channel.getByRole('button', { name: 'Открыть операцию' }).getAttribute('onclick'), 'openOpDetail(54)');

    await page.evaluate(() => { window.oldFixtureRequest = openAccount(31); });
    await oldRequested;
    await page.evaluate(() => openAccount(32));
    releaseOld();
    await page.evaluate(() => window.oldFixtureRequest);
    const card = page.locator('#acd-body');
    await card.getByText('Новый профиль', { exact: true }).waitFor();
    assert.equal(await card.getByText('Старый профиль', { exact: true }).count(), 0);
    await card.getByText('Чужих сеансов: 1', { exact: true }).waitFor();
    assert.equal(await card.getByRole('button', { name: 'Удалить аккаунт', includeHidden: true }).isVisible(), false);
    await card.getByText('Данные и возможности', { exact: true }).click();
    assert.equal(await card.getByText('Не проверено', { exact: true }).count(), 5);
    assert.equal(await card.getByText('✗ Нет', { exact: true }).count(), 1);
    assert.ok(await card.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    assert.deepEqual(errors, []);
    console.log('OK:', width, theme);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output, { recursive: true, force: true });
}
