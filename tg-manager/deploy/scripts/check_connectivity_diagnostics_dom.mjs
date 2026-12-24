// Exercise the production-lazy diagnosis screen without outbound requests.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const out = fs.mkdtempSync(path.join(os.tmpdir(), 'connectivity-diagnostics-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', out]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320, 390]) {
    const page = await browser.newPage({viewport: {width, height: 780}, hasTouch: true, isMobile: true,
      serviceWorkers: 'block'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.setDefaultTimeout(6500);
    let diagnostic, reads = 0;
    await page.addInitScript(() => {
      if (window !== window.top) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData: 'fixture', initDataUnsafe: {user: {id: 1}}, colorScheme: 'dark',
        themeParams: {}, platform: 'android', version: '8.0', ready: noop, expand: noop,
        onEvent: noop, offEvent: noop, setHeaderColor: noop, setBackgroundColor: noop,
        HapticFeedback: {impactOccurred: noop, notificationOccurred: noop},
        BackButton: {show: noop, hide: noop, onClick: noop}};
      Object.defineProperty(window, 'Telegram', {get: () => ({WebApp: wa}), set: noop});
    });
    await page.route('**/*', async route => {
      const req = route.request(), u = new URL(req.url()), p = u.pathname;
      if (p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType: 'application/javascript', body: ''});
      if (u.hostname !== 'fixture.invalid') return route.abort();
      if (p === '/api/miniapp/auth') return route.fulfill({json: {token: 'fixture', user_id: 1}});
      if (p === '/api/miniapp/diag') {
        reads++;
        assert.equal(req.method(), 'GET');
        return route.fulfill({json: {env: {api_configured: true}, accounts: {total: 1, with_session: 1},
          queue: {}, live_test: diagnostic}});
      }
      if (p.startsWith('/api/')) return route.fulfill({json: {ok: true, rows: [], items: [], total: 0}});
      const file = path.resolve(out, p.replace(/^\/miniapp\//, '') || 'index.html');
      if (!file.startsWith(out + path.sep) || !fs.existsSync(file)) return route.fulfill({status: 404});
      return route.fulfill({path: file, contentType: ({'.html': 'text/html', '.js': 'application/javascript',
        '.css': 'text/css'})[path.extname(file)]});
    });
    await page.goto('https://fixture.invalid/miniapp/');
    await page.waitForFunction(() => window.__appBooted === true);
    await page.evaluate(() => openDiag());
    const run = page.locator('#diagBtn'), result = page.locator('#diagResult');
    for (const [payload, label] of [
      [{ok:false, outcome:'deferred', status:'unknown', account:'Fixture', reason:'Сессия используется'},
        'Проверка подключения отложена'],
      [{ok:true, outcome:'confirmed', status:'active', account:'Fixture', latency_ms:3, via_proxy:false},
        'Подключение проверено'],
      [{ok:false, outcome:'unconfirmed', status:'unknown', account:'Fixture', reason:'Сбой сети'},
        'Подключение не подтверждено'],
      [{ok:false, outcome:'no_account', reason:'Нет активного аккаунта'}, 'Подключение не подтверждено'],
      [{ok:true, status:'active', account:'Fixture', latency_ms:0, via_proxy:true, reason:'Сессия используется'}, 'Подключение не подтверждено'],
    ]) {
      diagnostic = payload;
      await run.tap();
      await result.getByText(label, {exact: true}).first().waitFor({state:'visible'});
      const body = await result.innerText();
      assert.doesNotMatch(body, /Операции (не )?пойдут|любая запущенная операция/);
      if (payload.outcome === 'deferred' || !payload.outcome) {
        assert.match(body, /Сессия используется/);
        assert.doesNotMatch(await result.locator('[data-diag-connection]').innerText(),
          /через прокси|без прокси|прокси аккаунта|проверка за|· Активен/i);
      }
      const summary = await result.locator(':scope > .card').first().innerText();
      assert.match(summary, new RegExp(label));
      assert.ok(body.indexOf(label) < body.indexOf('Доступы и связь'));
      if (payload.outcome === 'confirmed') assert.match(summary, /готовность операций не проверялись/);
      const accounts = result.getByRole('button', {name: 'К аккаунтам', exact: true});
      const proxies = result.getByRole('button', {name: 'К прокси', exact: true});
      const showActions = !['confirmed', 'deferred'].includes(payload.outcome);
      assert.equal(await accounts.count(), Number(showActions));
      assert.equal(await proxies.count(), Number(showActions));
      if (showActions) {
        assert.equal(await accounts.getAttribute('onclick'), "goTab('accounts')");
        assert.equal(await proxies.getAttribute('onclick'), 'openProxies()');
        assert.ok(await accounts.isVisible() && await proxies.isVisible());
      }
    }
    assert.equal(reads, 5);
    // Headless fixture blocks service workers; ignore only this known sandbox error.
    assert.deepEqual(errors.filter(e => !e.includes('Service worker is disabled because the context is sandboxed')), []);
    console.log('OK connectivity diagnostics', width);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(out, {recursive:true, force:true});
}
