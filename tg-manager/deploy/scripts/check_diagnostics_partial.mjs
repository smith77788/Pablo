// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-diag-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    let mode = 'open', release;
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'diagnostics.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript', body:''});
      if (mode === 'unknown' && ['/accounts/health','/circuit_breaker','/analytics/realtime','/sys_health']
          .some(s => url.pathname === '/api/miniapp' + s)) {
        return route.fulfill({json:{unexpected:true}});
      }
      if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/health')) {
        let status = 200, body = {ok:true};
        switch (url.pathname.replace('/api/miniapp/', '')) {
          case 'accounts/health':
            body = {accounts:[], summary:{healthy:1, at_risk:2, quarantine:3, total:6}};
            if (mode === 'ok') body.summary = {healthy:6, at_risk:0, quarantine:0, total:6};
            if (mode === 'empty') body.summary = {healthy:0, at_risk:0, quarantine:0, total:0};
            break;
          case 'circuit_breaker':
            body = mode === 'open' ? {status:'open', failures:5, cooldown_remaining_s:120} : {status:'closed'};
            break;
          case 'analytics/realtime':
            if (mode === 'open') await new Promise(resolve => { release = resolve; });
            body = {active_operations:[{type:'fixture', id:12, status:'running'}], recent_events:[], account_status:{}, queue_depth:{}};
            break;
          case 'sys_health':
            body = mode === 'down' ? {status:'degraded', db:'error'} : {status:'ok', db:'ok'};
            if (mode === 'partial') { status = 500; body = {error:'test'}; }
            break;
        }
        return route.fulfill({status, json:body});
      }
      const name = url.pathname.replace(/^\/miniapp\//, '') || 'index.html';
      const file = path.resolve(output, name);
      if (!file.startsWith(output + path.sep) || !fs.existsSync(file)) return route.fulfill({status:404});
      const types = {'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);
    await page.goto('http://diagnostics.test/miniapp/');
    await page.evaluate(() => { window.diagOpen = openDiagnostics(); });
    const dg = page.locator('#dgBody');
    await dg.getByText('Предохранитель разомкнут',{exact:true}).waitFor({timeout:5000});
    await dg.getByText('Ждём: 1',{exact:false}).waitFor({timeout:5000});
    assert.ok(release, 'warning must be visible before the slow request completes');
    release();
    await page.evaluate(() => window.diagOpen);
    await dg.getByRole('button',{name:/#12/}).waitFor();
    assert.match(await dg.getByRole('status').innerText(), /предохранитель разомкнут/i);

    mode = 'partial';
    await page.evaluate(() => loadDiagnostics());
    assert.match(await dg.getByRole('status').innerText(), /3 на карантине/);
    assert.match(await dg.getByRole('status').innerText(), /Не ответили: 1/);
    if (process.env.DIAG_SCREENSHOTS) await page.screenshot({path: path.join(process.env.DIAG_SCREENSHOTS, `diagnostics-${width}-${theme}.png`)});
    if (process.env.DIAG_SCREENSHOTS) await page.screenshot({path:path.join(process.env.DIAG_SCREENSHOTS, width+'-'+theme+'.png')});
    const retry = dg.getByRole('button',{name:'Повторить проверки'});
    assert.equal(await retry.isVisible(), true);

    mode = 'down';
    await retry.click();
    await dg.getByText('База данных недоступна',{exact:true}).waitFor();
    await page.waitForFunction(() => !DG_LOADING);

    mode = 'unknown';
    await page.evaluate(() => loadDiagnostics());
    assert.match(await dg.getByRole('status').innerText(), /Нет полной картины/);
    assert.match(await dg.getByRole('status').innerText(), /Не ответили: 4/);

    mode = 'empty';
    await page.evaluate(() => loadDiagnostics());
    assert.match(await dg.getByRole('status').innerText(), /Нет аккаунтов в сводке/);

    mode = 'ok';
    await page.evaluate(() => loadDiagnostics());
    assert.match(await dg.getByRole('status').innerText(), /Проверки пройдены/);
    // Native button activation works with keyboard as well as touch.
    const op = dg.getByRole('button',{name:/#12/});
    await page.evaluate(() => { window.openOpDetail = id => { window.diagOperation = id; }; });
    await op.focus();
    await page.keyboard.press('Enter');
    assert.equal(await page.evaluate(() => window.diagOperation), 12);
    assert.ok(await dg.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    assert.deepEqual(errors, []);
    console.log(`OK ${width} ${theme}: early warning, partial failure, retry, empty cut, operation keyboard route`);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output, {recursive:true, force:true});
}
