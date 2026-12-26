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
let summaryMode = 'money-bad';
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname === '/health/ready' || url.pathname.startsWith('/api/')) {
    let data = {ok:true, items:[], rows:[], stats:{}, workspaces:[]};
    if (url.pathname === '/api/miniapp/dashboard') {
      data = {bots:42, accounts:1, recent_activity:[]};
    } else if (url.pathname === '/api/miniapp/summary') {
      const days = Number(url.searchParams.get('days'));
      if (summaryMode === 'money-refresh-failed') {
        res.writeHead(503, {'Content-Type':'application/json'});
        return res.end(JSON.stringify({error:'Синтетический сбой'}));
      }
        const money = {complete:true,orders:0,deals_won:0,by_currency:{},prev_by_currency:{},deals_by_currency:{}};
        const cases = {
          'money-bad':{...money,by_currency:{USD:true}},
          'money-legacy':{...money,complete:undefined},
          'money-legacy-positive':{...money,complete:undefined,orders:1,by_currency:{USD:2500},prev_by_currency:{USD:1000}},
          'money-partial':{...money,complete:false},
          'money-partial-positive':{...money,complete:false,orders:1,by_currency:{USD:2500},prev_by_currency:{USD:1000}},
          'money-zero':money,
          'money-positive':{...money,orders:1,by_currency:{USD:2500},prev_by_currency:{USD:1000}},
        };
        data = {
          days, has_resources:true, money:cases[summaryMode],
          leads:{value:days}, replies:{value:0}, reach:{value:null},
          attention:[], attention_total:0,
        };
    }
    res.writeHead(200, {'Content-Type':'application/json'});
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
  if (process.env.TEST_VIEWPORT && Number(process.env.TEST_VIEWPORT)!==width) continue;
  summaryMode = 'money-bad';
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
  const moneyTile = panel.locator('.ui-stat').filter({has:page.getByText('Деньги',{exact:true})});
  await moneyTile.locator('.ui-stat-val').waitFor({state:'visible'});
  for (const [mode, value, sub] of [
    ['money-bad','нет данных','Данные о суммах не подтверждены'],
    ['money-legacy','нет данных','Нет полных данных'],
    ['money-legacy-positive','$25','Нет полных данных'],
    ['money-partial','нет данных','Нет полных данных'],
    ['money-partial-positive','$25','Нет полных данных'],
    ['money-zero','0','заказов: 0'],
    ['money-positive','$25','заказов: 1'],
  ]) {
    summaryMode = mode;
    await page.waitForFunction(()=>!loadSummary.pending);
    await page.evaluate(()=>loadSummary());
    assert.equal(await moneyTile.locator('.ui-stat-val').textContent(),value,mode);
    assert.match(await moneyTile.textContent(),new RegExp(sub),mode);
    if (mode==='money-partial-positive'||mode==='money-legacy-positive') assert.doesNotMatch(await moneyTile.textContent(),/150%/);
    if (mode==='money-positive') assert.match(await moneyTile.textContent(),/150%/);
    if (mode==='money-legacy-positive') {
      summaryMode = 'money-refresh-failed';
      await page.evaluate(()=>loadSummary());
      assert.equal(await moneyTile.locator('.ui-stat-val').textContent(),'$25');
      assert.match(await moneyTile.textContent(),/Нет полных данных/);
      await panel.getByRole('status').getByText(/предыдущие данные, они могут быть устаревшими/).waitFor();
    }
  }
  assert.deepEqual(await page.evaluate(()=>[dt(false),dt('2026-02-30'),ago(Date.now()+60000),exactNum(true)]),['','','через 1 мин','—']);
  assert.deepEqual(errors,[]);
  console.log(`OK ${width} ${theme}: strict money receipts, partial / legacy / zero / positive, shared date/number helper`);
  await page.close();
  }
} finally {
  await browser?.close();
  if (server.listening) await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  fs.rmSync(dir, { recursive: true, force: true });
}
