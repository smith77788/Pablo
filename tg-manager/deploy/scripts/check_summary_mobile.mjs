// Production lazy-bundle Home Summary regression. Synthetic data only.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'summary-mobile-'));
const title = 'СинтетическоеНазвание'.repeat(10);
const detail = 'ПроверкаДлинногоОписания'.repeat(12);
const actionLabel = 'ОткрытьПанельПодробностей'.repeat(4);
const requestDays = [];
let summaryMode = 'cold-error', dashboardCalls = 0;
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname === '/health/ready' || url.pathname.startsWith('/api/')) {
    let status = 200;
    let data = {ok:true, items:[], rows:[], stats:{}, workspaces:[]};
    if (url.pathname === '/api/miniapp/dashboard') {
      dashboardCalls++;
      data = {bots:42, accounts:1, recent_activity:[]};
    } else if (url.pathname === '/api/miniapp/summary') {
      const days = Number(url.searchParams.get('days'));
      requestDays.push(days);
      if (summaryMode === 'cold-error' || summaryMode === 'refresh-error') {
        status = 500;
        data = {error:'Синтетический сбой'};
      } else {
        const empty = summaryMode === 'empty';
        data = {
          days, has_resources:!empty, money:null,
          leads:{value:empty ? null : days}, replies:{value:0}, reach:{value:null},
          attention:empty ? [] : [{title,detail,severity:'medium',action:{label:actionLabel,screen:'accounts'}}],
          attention_total:empty ? 0 : 2,
        };
      }
    }
    res.writeHead(status, {'Content-Type':'application/json'});
    return res.end(JSON.stringify(data));
  }
  const file = path.resolve(dir, url.pathname.replace(/^\/miniapp\//, '') || 'index.html');
  if (!file.startsWith(dir + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    res.writeHead(404); return res.end();
  }
  res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'application/javascript'
    : file.endsWith('.css') ? 'text/css' : 'text/html' });
  res.end(fs.readFileSync(file));
});

let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root, 'mini_app'), dir], { cwd: root });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
  requestDays.length = 0;
  dashboardCalls = 0;
  summaryMode = 'cold-error';
  const page = await browser.newPage({ viewport: { width, height: 844 }, isMobile:width<500, timezoneId:'Europe/Kyiv' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== '127.0.0.1') return route.abort();
    if (url.pathname.endsWith('/telegram-web-app.js')) {
      return route.fulfill({ contentType: 'application/javascript', body: '' });
    }
    return route.continue();
  });
  await page.addInitScript(currentTheme => {
    if (window.top !== window.self) return;
    window.__lzNoIdle = true;
    const noop = () => {};
    const wa = { initData: 'stub', initDataUnsafe: { user: { id: 1, first_name: 'Тест' } },
      colorScheme: currentTheme, themeParams: {}, platform: 'android', version: '8.0',
      isVersionAtLeast: () => true, ready: noop, expand: noop, onEvent: noop, offEvent: noop,
      setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
      HapticFeedback: { impactOccurred: noop }, BackButton: { show: noop, hide: noop, onClick: noop } };
    Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: wa }), set: noop });
    localStorage.setItem('infragram_session_token', 'stub');
  }, theme);
  await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
  const panel = page.locator('#summaryWrap');
  const status = panel.getByRole('status');
  const retry = panel.getByRole('button',{name:'Повторить',exact:true});
  const homeKpis = page.locator('#kpiScroll .kpi-chip');
  await status.getByText('Итоги недоступны. Это не нулевые значения.',{exact:false}).waitFor();
  await homeKpis.first().waitFor({state:'visible'});
  assert.match(await homeKpis.first().textContent(),/42/);
  assert.equal(await retry.count(),1);
  assert.equal(await panel.locator('.ui-stat').count(),0);
  assert.deepEqual(requestDays,[7]);
  const initialDashboardCalls=dashboardCalls;

  summaryMode = 'long';
  await retry.focus();
  await retry.press('Enter');
  await status.getByText(/Итоги обновлены/).waitFor();
  assert.equal(await status.evaluate(el=>el===document.activeElement),true);
  assert.equal(dashboardCalls,initialDashboardCalls);
  assert.deepEqual(requestDays,[7,7]);
  const card = panel.locator('.ui-alert');
  for (const [locator, value] of [[card.locator('.ui-alert-title'),title],
                                   [card.locator('.ui-alert-detail'),detail],
                                   [card.getByRole('button',{name:actionLabel}),actionLabel]]) {
    assert.equal(await locator.textContent(),value);
    const layout=await locator.evaluate(el=>{
      const range=document.createRange();
      range.selectNodeContents(el);
      const card=el.closest('.ui-alert').getBoundingClientRect();
      const rects=[...range.getClientRects()];
      return {inside:rects.every(r=>r.left>=card.left-1 && r.right<=card.right+1),
        wraps:rects.length>1};
    });
    assert.equal(layout.inside,true,`clipped long content at ${width}`);
    if (width===320) assert.equal(layout.wraps,true);
  }
  const more = panel.getByRole('button',{name:/Все 2/});
  assert.equal(await more.evaluate(el=>el.tagName),'BUTTON');
  const open = panel.getByRole('button',{name:/Подробнее/});
  await open.focus();
  assert.equal(await open.evaluate(el=>getComputedStyle(el).outlineStyle==='solid' &&
    parseFloat(getComputedStyle(el).outlineWidth)>=2),true);
  await open.press('Enter');
  await page.locator('#s-uni-dash.show').waitFor();
  await page.evaluate(()=>back());

  const period = panel.getByRole('group',{name:'Период итогов'});
  summaryMode = 'empty';
  const month = period.getByRole('button',{name:'30 дней'});
  await month.focus();
  await month.press('Space');
  await panel.getByText('Пока нечего проверять',{exact:true}).waitFor();
  assert.equal(await month.getAttribute('aria-pressed'),'true');
  assert.equal(await month.evaluate(el=>el===document.activeElement),true);
  assert.equal(await panel.locator('.ui-stat-val.is-empty').count(),3);
  assert.equal(await panel.locator('.ui-stat-val').filter({hasText:/^0$/}).count(),1);
  assert.equal(await panel.getByRole('button',{name:/Подключить бота/}).count(),1);
  assert.deepEqual(requestDays,[7,7,30]);

  summaryMode = 'refresh-error';
  // Trigger the same panel refresh used when Home is reloaded. Retry itself
  // is exercised using the real button rather than direct calls.
  await page.evaluate(()=>loadSummary());
  await status.getByText(/предыдущие данные, они могут быть устаревшими/).waitFor();
  await panel.getByText('Пока нечего проверять',{exact:true}).waitFor();
  assert.equal(await retry.count(),1);
  assert.equal(dashboardCalls,initialDashboardCalls);
  assert.match(await homeKpis.first().textContent(),/42/);
  summaryMode = 'long';
  await retry.click();
  await panel.getByText(title,{exact:true}).waitFor();
  assert.deepEqual(requestDays,[7,7,30,30,30]);
  assert.deepEqual(errors,[]);
  console.log(`OK ${width} ${theme}: Home Summary, long content, empty ≠ zero, keyboard, isolated 500/retry`);
  await page.close();
  }
} finally {
  await browser?.close();
  if (server.listening) await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  fs.rmSync(dir, { recursive: true, force: true });
}
