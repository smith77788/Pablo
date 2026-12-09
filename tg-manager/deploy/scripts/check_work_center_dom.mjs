// Production-bundle Work Center journey, on synthetic data only.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'work-center-'));
const workspace = { id: 91, name: 'Команда продукта', description: 'Стенд', member_count: 1, role: 'owner' };
const seed = [
  {contact_id:'12345678-1234-4234-8234-123456789abc',contact_name:'Алексей · Север',stage:'negotiation',
    due:'2026-12-02T08:00:00Z',version:'2026-12-02T07:00:00Z',note:'Обсудить условия договора',bucket:'overdue'},
  {contact_id:'22345678-1234-4234-8234-123456789abc',contact_name:'Мария · Берег',stage:'proposal',
    due:'2026-12-03T13:00:00Z',version:'2026-12-03T07:00:00Z',note:'Подготовить ответ по смете',bucket:'overdue'},
  {contact_id:'32345678-1234-4234-8234-123456789abc',contact_name:'Олег · Студия',stage:'contact',
    due:'2026-12-04T13:00:00Z',version:'2026-12-04T07:00:00Z',note:'Уточнить доступное время встречи',bucket:'today'},
  {contact_id:'42345678-1234-4234-8234-123456789abc',contact_name:'Команда · Речной',stage:'lead',
    due:'2026-12-06T13:00:00Z',version:'2026-12-03T07:00:00Z',note:'Проверить готовность к началу',bucket:'upcoming'},
];
let tasks, mutations, failingSpace, receiptRequests, failingReceipt, fleetQueries, reminderQueries;
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname === '/health/ready') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ok:true}));
  }
  if (url.pathname.startsWith('/api/')) {
    let body = { items: [], rows: [], stats: {}, ok: true };
    let status = 200;
    if (url.pathname === '/api/miniapp/crm/workbench') {
      let bucket = url.searchParams.get('bucket');
      reminderQueries.push(bucket);
      assert.match(url.searchParams.get('tz'), /^Europe\/(Kyiv|Kiev)$/);
      const counts = Object.fromEntries(['overdue','today','upcoming'].map(key=>[key,tasks.filter(t=>t.bucket===key).length]));
      if (bucket === 'attention') bucket = Object.keys(counts).find(key=>counts[key]) || 'upcoming';
      body = { bucket, counts, tasks:tasks.filter(t=>t.bucket===bucket), has_more:false };
    } else if (url.pathname.startsWith('/api/miniapp/crm/workbench/') && req.method === 'POST') {
      const id = url.pathname.split('/')[5];
      let raw = '';
      for await (const part of req) raw += part;
      const data = JSON.parse(raw);
      mutations.push({id, ...data});
      const task = tasks.find(t=>t.contact_id===id);
      if (!task || task.due!==data.due || task.version!==data.version) {
        status=409; body={error:'Напоминание уже изменено. Обновите рабочий центр.'};
      } else if (data.action==='complete') {
        tasks=tasks.filter(t=>t!==task);
      } else if (data.action==='tomorrow') {
        task.bucket='upcoming'; task.due='2026-12-05T07:00:00Z'; task.version='2026-12-04T01:13:00Z';
      }
    } else if (url.pathname === '/api/miniapp/fleet/registry') {
      fleetQueries.push(url.searchParams.get('attention'));
      body = {items:[],total:0,offset:0,has_more:false};
    } else if (url.pathname === '/api/miniapp/uch/bulk/results') {
      assert.equal(req.method,'GET');
      receiptRequests++;
      if (failingReceipt) { status=500; body={}; }
      else body={results:[{operation:'rating',completed_at:'2026-12-04T08:00:00Z',
                            updated:14,unchanged:12,unavailable:3}]};
    } else if (url.pathname === '/api/miniapp/workspaces') {
      if (failingSpace) { status=500; body={error:'Список временно недоступен'}; }
      else body={workspaces:[workspace]};
    } else if (url.pathname === '/api/miniapp/workspace/91') {
      body={workspace,members:[{user_id:1,role:'owner',first_name:'Тест',is_me:true}],my_role:'owner',can_invite:false};
    } else if (url.pathname.startsWith('/api/miniapp/uch/contacts/')) {
      const task = seed.find(t=>url.pathname.endsWith(t.contact_id));
      body = {contact:{id:task?.contact_id,first_name:task?.contact_name,notes:'Синтетическая карточка'}};
    }
    res.writeHead(status, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify(body));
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
  for (const [width,theme] of [[320,'dark'],[390,'dark'],[1280,'light']]) {
  tasks=structuredClone(seed); mutations=[]; failingSpace=false; receiptRequests=0; failingReceipt=true; fleetQueries=[]; reminderQueries=[];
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
  await page.locator('#s-home').getByRole('button',{name:'Рабочий центр',exact:true}).click();
  const pageRoot=page.locator('#s-work-center');
  const taskList=page.locator('#workCenterTasks');
  const spaces=page.locator('#workCenterSpaces');
  await taskList.getByText('Алексей · Север').waitFor({state:'visible'});
  await spaces.getByRole('button',{name:workspace.name}).waitFor({state:'visible'});
  await page.locator('#workCenterHealth').getByText('Сервис доступен',{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1), true);
  assert.equal(receiptRequests,0);
  assert.deepEqual(reminderQueries,['attention']);
  assert.equal(await page.evaluate(() => !!(document.getElementById('workCenterTasksTitle')
    .compareDocumentPosition(document.getElementById('workCenterFleet')) & Node.DOCUMENT_POSITION_FOLLOWING)),true);
  await pageRoot.getByRole('button',{name:'Проблемы парка'}).click();
  await page.locator('#workCenterFleetStatus').getByText(/Срез/).waitFor();
  assert.deepEqual(fleetQueries,['1']);
  await page.locator('#workCenterFleet > summary').click();
  const receiptPanel=page.locator('#workCenterReceipts');
  await receiptPanel.locator('summary').click();
  await receiptPanel.getByRole('button',{name:'Повторить'}).waitFor();
  await taskList.getByText('Алексей · Север').waitFor();
  failingReceipt=false;
  await receiptPanel.getByRole('button',{name:'Повторить'}).click();
  await receiptPanel.getByText('Изменено: 14 · уже так: 12 · недоступно: 3').waitFor();
  await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/?reopen=1#workcenter&tgWebAppPlatform=android`);
  await taskList.getByText('Алексей · Север').waitFor({state:'visible'});
  await receiptPanel.locator('summary').click();
  await receiptPanel.getByText('Изменено: 14 · уже так: 12 · недоступно: 3').waitFor();
  await receiptPanel.locator('summary').click();

  if (process.env.WORK_CENTER_SCREENSHOTS) {
    fs.mkdirSync(process.env.WORK_CENTER_SCREENSHOTS, {recursive:true});
    await page.screenshot({animations:"disabled",path:path.join(process.env.WORK_CENTER_SCREENSHOTS,`work-center-${width}-${theme}.png`)});
  }
  await taskList.locator('article').first().getByRole('button',{name:'Карточка'}).click();
  await page.locator('#crmClientBody').getByRole('heading',{name:'Алексей · Север'}).waitFor({state:'visible'});
  await page.evaluate(()=>back());
  await taskList.getByText('Алексей · Север').waitFor({state:'visible'});
  await taskList.locator('article').first().getByRole('button',{name:'Готово'}).click();
  await page.locator('#workCenterNotice').getByText('Напоминание завершено').waitFor();
  assert.equal(await taskList.getByText('Алексей · Север').count(),0);
  await taskList.locator('article').first().getByRole('button',{name:'На завтра'}).click();
  await page.locator('#workCenterNotice').getByText(/Перенесено на завтра/).waitFor();
  await pageRoot.getByRole('button',{name:/Далее/}).click();
  await taskList.getByText('Мария · Берег').waitFor({state:'visible'});
  assert.deepEqual(mutations.map(x=>x.action), ['complete','tomorrow']);
  await spaces.getByRole('button',{name:workspace.name}).click();
  await page.locator('#wsdTitle').getByText(workspace.name,{exact:false}).waitFor();
  failingSpace=true;
  await page.evaluate(()=>back());
  await spaces.getByRole('button',{name:/Повторить/}).waitFor();
  await taskList.getByText('Мария · Берег').waitFor({state:'visible'});
  failingSpace=false;
  await spaces.getByRole('button',{name:/Повторить/}).click();
  await spaces.getByRole('button',{name:workspace.name}).waitFor();
  assert.deepEqual(errors, []);
  console.log(`OK: ${width} ${theme}, Home → queue → client → complete/snooze → workspace; isolated panel failure`);
  await page.close();
  }

} finally {
  await browser?.close();
  if (server.listening) await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  fs.rmSync(dir, { recursive: true, force: true });
}
