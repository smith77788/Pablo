// Verify the production-lazy screen on synthetic, read-only Fleet Doctor data.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infragram-fleet-lease-dom-'));
let browser;
const defects = [];
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, userId] of [[320, 111], [390, 222]]) {
    const page = await browser.newPage({ viewport: { width, height: 844 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(8000);
    const errors = [], fleetRequests = [];
    let modern = false;
    let counts = { running_ops: 1, pending_ops: 4 };
    let delay = null;
    let fail = false;
    let leases = 1;
    let transport;
    let heldBlocker = null, trustVerdict = false, authCalls = 0;
    page.on('pageerror', err => errors.push(err.message));
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.hostname !== 'lease.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) {
        return route.fulfill({ contentType: 'application/javascript', body: '' });
      }
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname === '/api/miniapp/auth') { authCalls++; return route.fulfill({json:{token:'synthetic',user_id:userId}}); }
        if (url.pathname.startsWith('/api/miniapp/fleet/')) {
          fleetRequests.push([req.method(), url.pathname, url.search, req.postData()]);
        }
        if (url.pathname === '/api/miniapp/fleet/diagnose/blocked') {
          const step = url.searchParams.get('step');
          const hold = heldBlocker;
          if (hold) {
            heldBlocker = null;
            hold.started();
            await hold.until;
            if (hold.unauthorized) return route.fulfill({status:401, json:{error:'Old request'}});
          }
          return route.fulfill({json:{items:[{id:7000+width,label: step+' fixture',reason:'fixture'}]}});
        }
        if (url.pathname === '/api/miniapp/fleet/diagnose') {
          const snapshot = counts;
          const failure = fail;
          const hold = delay;
          if (hold) {
            delay = null;
            hold.started();
            await hold.until;
          }
          if (failure) return route.fulfill({ status: 500, json: { error: 'synthetic outage' } });
          return route.fulfill({ json: {
            verdict: trustVerdict ? {key:'trust_unknown',ok:false,text:'Не у всех есть оценка доверия.'} : {ok:true,text:'Синтетическая проверка'},
            funnel: { total: width === 320 ? 6 : 7, in_operation: modern ? leases : 2,
              ...(modern ? { stale_operation_flags: width === 320 ? 3 : 4 } : {}) },
            stuck: snapshot, transport,
          } });
        }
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
        BackButton: { show: noop, hide: noop, onClick: cb => { window.fixtureNativeBack = cb; } } };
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
    const values = body.locator('.kpi-val');
    counts = { running_ops: 0 };
    await page.evaluate(() => fleetDoctorLoad());
    async function tally(expected, stage) {
      const actual = await values.allTextContents();
      if (actual.join('|') !== expected.join('|'))
        defects.push(`${width} ${stage}: have [${actual}], expected [${expected}]`);
    }
    await tally(['0', '—', '1'], 'missing pending, confirmed zero running');
    if (await body.getByText('Не все показатели подтверждены.', { exact: true }).count() !== 1)
      defects.push(`${width} missing uncertainty note`);

    counts = { running_ops: '0', pending_ops: -1 };
    leases = null;
    await page.evaluate(() => fleetDoctorLoad());
    await tally(['—', '—', '—'], 'malformed counts');
    leases = 1;

    let started, release;
    const begun = new Promise(resolve => { started = resolve; });
    delay = { started, until: new Promise(resolve => { release = resolve; }) };
    counts = { running_ops: 0, pending_ops: 0 };
    await page.evaluate(() => { window.lateFleet = fleetDoctorLoad(); });
    await begun;
    counts = { running_ops: 3, pending_ops: 0 };
    await page.evaluate(() => fleetDoctorLoad());
    assert.deepEqual(await values.allTextContents(), ['3', '0', '1']);
    release();
    await page.evaluate(() => window.lateFleet);
    await tally(['3', '0', '1'], 'older zero snapshot retired');
    assert.equal(await body.getByText('Не все показатели подтверждены.', { exact: true }).count(), 0);

    fail = true;
    await page.evaluate(() => fleetDoctorLoad());
    assert.equal(await values.count(), 0);
    await body.getByText('Повторить', { exact: false }).first().waitFor();
    fail = false;
    await page.evaluate(() => fleetDoctorLoad());
    assert.deepEqual(await values.allTextContents(), ['3', '0', '1']);
    // A failed older refresh must not replace a confirmed current snapshot.
    let errorStarted, sendError;
    const errorInFlight = new Promise(resolve => { errorStarted = resolve; });
    fail = true;
    delay = { started: errorStarted, until: new Promise(resolve => { sendError = resolve; }) };
    await page.evaluate(() => { window.lateFleet = fleetDoctorLoad(); });
    await errorInFlight;
    fail = false;
    counts = { running_ops: 5, pending_ops: 2 };
    await page.evaluate(() => fleetDoctorLoad());
    sendError();
    await page.evaluate(() => window.lateFleet);
    await tally(['5', '2', '1'], 'older failed snapshot retired');
    transport = {total: 5, with_proxy: 2, with_relay: 2, direct_only: 2};
    await page.evaluate(() => fleetDoctorLoad());
    assert.match(await body.innerText(), /без своего прокси и релея:\s*2/);
    assert.equal(await body.getByText('Фактический маршрут не проверялся.', {exact:false}).count(), 1);
    transport = {total: null, with_proxy: null, with_relay: null, direct_only: null};
    await page.evaluate(() => fleetDoctorLoad());
    assert.equal(await body.getByText('Настройки транспорта не удалось проверить.', {exact:true}).count(), 1);
    assert.equal(await body.getByText('без своего прокси и релея:', {exact:false}).count(), 0);
    assert.deepEqual(fleetRequests, Array.from({ length: 12 }, () => ['GET', '/api/miniapp/fleet/diagnose', '', null]));
    const detail = page.locator('#s-fdblocked.show');
    for (const unauthorized of [false, true]) {
      let mark, finish;
      const begun = new Promise(resolve => { mark = resolve; });
      heldBlocker = { started: mark, unauthorized, until: new Promise(resolve => { finish = resolve; }) };
      await page.evaluate(() => { window.priorBlocker = fdBlocked('operable_join'); });
      await begun;
      await page.evaluate(() => window.fixtureNativeBack());
      await page.evaluate(() => fdBlocked('operable_invite'));
      await detail.getByText('operable_invite fixture',{exact:true}).waitFor();
      const before = fleetRequests.length, savedAuth = authCalls;
      finish();
      await page.evaluate(() => window.priorBlocker);
      if (await detail.getByText('operable_invite fixture',{exact:true}).count() !== 1) defects.push(width + ' current blocker result erased, old 401=' + unauthorized);
      if (await detail.getByText('operable_join fixture',{exact:true}).count()) defects.push(width + ' stale blocker displayed, old 401=' + unauthorized);
      if (fleetRequests.length !== before || authCalls !== savedAuth) defects.push(width + ' old blocker API replay, old 401=' + unauthorized);
      await page.evaluate(() => window.fixtureNativeBack());
      await body.waitFor();
    }
    trustVerdict = true;
    await page.evaluate(() => fleetDoctorLoad());
    const priorAuth = authCalls;
    heldBlocker = {started:()=>{}, unauthorized:true, until:Promise.resolve()};
    await body.getByRole('button',{name:'Показать аккаунты'}).click();
    await detail.getByText('operable_join fixture',{exact:true}).waitFor();
    assert.match(await detail.locator('#fdb-title').innerText(), /Не прошли порог вступления/);
    assert.equal(authCalls,priorAuth+1,'the still-current request can reauthorize');
    assert.equal(fleetRequests.at(-1)[2],'?step=operable_join');
    await page.evaluate(() => window.fixtureNativeBack());
    await body.waitFor();
    assert.ok(fleetRequests.every(request => request[0] === 'GET' && request[3] === null));
    assert.deepEqual(errors, []);
    if (!defects.some(d => d.startsWith(String(width))))
      console.log(`PASS ${width}: zero vs unknown, older snapshot retired, error and recovery; read-only`);
    await page.close();
  }
  assert.deepEqual(defects, []);
} finally {
  if (browser) await browser.close();
  fs.rmSync(output, { recursive: true, force: true });
}
