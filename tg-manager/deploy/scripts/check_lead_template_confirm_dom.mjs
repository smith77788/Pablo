// Production lazy build; every network request is intercepted.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const out = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-lead-confirm-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    'mini_app', out]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 844 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(3500);
    let templates = [{ id: 11, title: 'Напоминание', body: 'Первый текст', custom: true },
      { id: 22, title: "O'Brien · заявка", body: 'Второй текст', custom: true },
      { id: 33, title: 'Встроенный', body: 'Не удаляется', custom: false }];
    const deletes = [], errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url()), pathname = url.pathname;
      if (url.hostname !== 'lead-confirm.test') return route.abort();
      if (pathname.endsWith('/telegram-web-app.js')) return route.fulfill({ contentType: 'application/javascript', body: '' });
      if (pathname === '/api/miniapp/leads') return route.fulfill({ json: { templates, leads: [], stats: {} } });
      const match = pathname.match(/^\/api\/miniapp\/leads\/templates\/(\d+)$/);
      if (match && request.method() === 'DELETE') {
        deletes.push(Number(match[1]));
        if (deletes.length === 1) return route.fulfill({ status: 503, json: {error:'Fixture refusal'} });
        templates = templates.filter(t => t.id !== Number(match[1]));
        return route.fulfill({ json: { ok: true } });
      }
      if (pathname.endsWith('/auth')) return route.fulfill({ json: { token: 'fixture-token', user_id: 1 } });
      if (pathname.startsWith('/api/')) return route.fulfill({ json: { ok: true } });
      const target = path.resolve(out, pathname.replace(/^\/miniapp\//, '') || 'index.html');
      if (!target.startsWith(out + path.sep) || !fs.existsSync(target)) return route.fulfill({ status: 404 });
      return route.fulfill({ path: target, contentType: { '.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css' }[path.extname(target)] });
    });
    await page.addInitScript(() => {
      if (window.top !== window.self || window.origin !== 'http://lead-confirm.test') return;
      const noop = () => {};
      window.__lzNoIdle = true;
      window.fixtureDialogs = [];
      const wa = { initData: 'fixture-data', initDataUnsafe: { user: { id: 1, first_name: 'Test' } },
        colorScheme: 'dark', version: '8.0', platform: 'android', themeParams: {},
        ready: noop, expand: noop, onEvent: noop, offEvent: noop,
        setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        showConfirm(message, resolve) { window.fixtureDialogs.push({message, resolve}); },
        HapticFeedback: { impactOccurred: noop, notificationOccurred: noop },
        BackButton: { show: noop, hide: noop, onClick: noop } };
      Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: wa }), set: noop });
      localStorage.setItem('infragram_session_token', 'fixture-token');
    });
    await page.goto('http://lead-confirm.test/miniapp/');
    await page.evaluate(() => openLeadDesk());
    const modal = page.locator('#ldMbg');
    const buttons = modal.getByRole('button', {name:'Удалить шаблон',exact:true});
    assert.equal(await buttons.count(),2, 'built-in templates cannot be removed');
    const waitForPrompt = i => page.waitForFunction(i => window.fixtureDialogs.length > i, i, {timeout:1500});
    const resolvePrompt = (i,value) => page.evaluate(([i,value]) => window.fixtureDialogs[i].resolve(value), [i,value]);
    await buttons.nth(1).click();
    await waitForPrompt(0);
    assert.deepEqual(deletes,[]);
    assert.equal(await page.evaluate(() => window.fixtureDialogs[0].message), "Удалить шаблон «O'Brien · заявка»?");
    await resolvePrompt(0,false);
    assert.deepEqual(deletes,[]);
    await buttons.first().click();
    await waitForPrompt(1);
    await modal.getByRole('button',{name:'Закрыть',exact:true}).click();
    await page.evaluate(() => openLeadDesk());
    await resolvePrompt(1,true);
    assert.deepEqual(deletes,[]);
    await buttons.nth(1).click();
    await waitForPrompt(2);
    await page.evaluate(() => { TK = 'fixture-fresh-session'; });
    await resolvePrompt(2,true);
    assert.deepEqual(deletes,[]);
    await buttons.nth(1).click();
    assert.equal(await page.evaluate(() => window.fixtureDialogs.length),3,'old rendered data cannot seed a fresh confirmation');
    assert.deepEqual(deletes,[]);
    await page.evaluate(() => openLeadDesk());
    await buttons.nth(1).click();
    await waitForPrompt(3);
    await buttons.first().evaluate(el => el.click());
    assert.equal(await page.evaluate(() => window.fixtureDialogs.length),4);
    const rejected = page.waitForResponse(res => res.request().method()==='DELETE');
    await resolvePrompt(3,true);
    assert.equal((await rejected).status(),503);
    await page.locator('#toast').getByText(/Не удалось|Ошибка|временно/).waitFor();
    assert.equal(await modal.getByText("O'Brien · заявка",{exact:true}).isVisible(),true);
    assert.deepEqual(deletes,[22], 'a failed delete is not retried automatically');
    await buttons.nth(1).click();
    await waitForPrompt(4);
    const deleted = page.waitForResponse(res => res.request().method()==='DELETE');
    await resolvePrompt(4,true);
    assert.equal(new URL((await deleted).url()).pathname,'/api/miniapp/leads/templates/22');
    await modal.getByText('Напоминание',{exact:true}).waitFor();
    await modal.getByText("O'Brien · заявка",{exact:true}).waitFor({state:'hidden'});
    assert.deepEqual(deletes,[22,22]);
    assert.deepEqual(errors,[]);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),width);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(out, { recursive: true, force: true });
}
