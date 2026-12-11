// Verify the production-lazy screen on synthetic, read-only Fleet Doctor data.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infragram-fleet-lease-dom-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, userId] of [[320, 111], [390, 222]]) {
    const page = await browser.newPage({ viewport: { width, height: 844 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(8000);
    const errors = [], fleetRequests = [];
    let modern = false;
    page.on('pageerror', err => errors.push(err.message));
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.hostname !== 'lease.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) {
        return route.fulfill({ contentType: 'application/javascript', body: '' });
      }
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname === '/api/miniapp/auth') return route.fulfill({ json: { token: 'synthetic', user_id: userId } });
        if (url.pathname.startsWith('/api/miniapp/fleet/')) {
          fleetRequests.push([req.method(), url.pathname, url.search, req.postData()]);
        }
        if (url.pathname === '/api/miniapp/fleet/diagnose') return route.fulfill({ json: {
          verdict: { ok: true, text: 'Синтетическая проверка' },
          funnel: { total: width === 320 ? 6 : 7, in_operation: modern ? 1 : 2,
            ...(modern ? { stale_operation_flags: width === 320 ? 3 : 4 } : {}) },
          stuck: { running_ops: 1, pending_ops: 4 },
        } });
        return route.fulfill({ json: { ok: true } });
      }
      const name = url.pathname.replace(/^\/miniapp\//, '') || 'index.html';
      const file = path.resolve(output, name);
      if (!file.startsWith(output + path.sep) || !fs.existsSync(file)) return route.fulfill({ status: 404 });
      const types = { '.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css' };
      return route.fulfill({ path: file, contentType: types[path.extname(file)] });
    });
    await page.addInitScript(id => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const WA = { initData: 'stub', initDataUnsafe: { user: { id } }, platform: 'android', colorScheme: 'dark',
        themeParams: {}, ready: noop, expand: noop, onEvent: noop, offEvent: noop,
        setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        BackButton: { show: noop, hide: noop, onClick: noop } };
      Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: WA }), set: noop });
      localStorage.setItem('infragram_session_token', 'synthetic');
    }, userId);
    await page.goto('http://lease.test/miniapp/');
    const body = page.locator('#s-fleetdoctor.show #fleetDoctorBody');
    await page.evaluate(() => { openFleetDoctor(); });
    const old = body.getByText('Занято акк.', { exact: true });
    await old.waitFor();
    assert.equal(await body.getByText('Старые флаги без аренды:', { exact: false }).count(), 0);
    assert.equal(await old.evaluate(el => el.parentElement.querySelector('.kpi-val').textContent), '2');

    modern = true;
    await page.evaluate(() => { fleetDoctorLoad(); });
    const label = body.getByText('Аренды в БД', { exact: true });
    await label.waitFor();
    assert.equal(await old.count(), 0);
    assert.equal(await label.evaluate(el => el.parentElement.querySelector('.kpi-val').textContent), '1');
    assert.equal(await label.evaluate(el => el.parentElement.hasAttribute('onclick')), false);
    await body.getByText('Старые флаги без аренды: ' + (width === 320 ? 3 : 4), { exact: true }).waitFor();
    assert.ok(await body.evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'horizontal overflow');
    assert.deepEqual(fleetRequests, Array.from({ length: 2 }, () => ['GET', '/api/miniapp/fleet/diagnose', '', null]));
    assert.deepEqual(errors, []);
    console.log(`PASS ${width}: legacy label then distinct lease/stale data, no writes or overflow`);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output, { recursive: true, force: true });
}
