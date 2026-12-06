// Local mobile CRM scenario on the shipped Mini App bundle; no Telegram calls.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'crm-client-'));
const clientId = '12345678-1234-4234-8234-123456789abc';
const crmPath = '/api/miniapp/uch/contacts/'+clientId;
const initialVersion = '2026-12-04T00:00:00+00:00';
const conflictVersion = '2026-12-04T00:00:20+00:00';
const contact = { updated_at: initialVersion, id: clientId, first_name: 'Проверочный клиент', last_name: 'Тестов',
  username: 'crm_fixture', phones: ['+380001234567'], tags: ['первичный'], notes: 'Черновик' };
const writes = [];
let failSave = true, cardView = null;
const listRequests = [];
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname.startsWith('/api/')) {
    let body = { items: [], rows: [], stats: {}, ok: true };
    let status = 200;
    if (url.pathname === '/api/miniapp/crm/contacts') {
      const q = url.searchParams.get('q');
      const facets = url.searchParams.get('facets');
      listRequests.push({q, facets});
      if (q === 'старый') {
        await new Promise(resolve => setTimeout(resolve, 900));
        body = { contacts: [{ ...contact, first_name: 'Старый ответ' }], total: 1, all_tags: [] };
      } else {
        body = { contacts: [{ ...contact, phone: contact.phones[0] }], total: 1, all_tags: contact.tags };
      }
      if (facets === '0') delete body.all_tags;
    } else if (url.pathname === crmPath && req.method === 'GET') {
      cardView = url.searchParams.get('view');
      body = { contact };
    } else if (url.pathname === crmPath && req.method === 'POST') {
      let raw = '';
      for await (const part of req) raw += part;
      const fields = JSON.parse(raw);
      writes.push(fields);
      if (failSave) {
        status = 400;
        body = {error:'Проверочная ошибка сохранения'};
      } else if (fields.expected_updated_at !== contact.updated_at) {
        status = 409;
        body = {error:'Карточка уже изменена'};
      } else {
        const {expected_updated_at, ...patch} = fields;
        Object.assign(contact, patch);
        contact.updated_at = new Date(Date.parse(expected_updated_at)+1000).toISOString();
        body = {ok:true, updated_at:contact.updated_at};
      }
    } else if (url.pathname === crmPath+'/crm') {
      body = { crm: {stage:'lead'}, activity: [] };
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
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true });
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
  await page.addInitScript(() => {
    if (window.top !== window.self) return;
    window.__lzNoIdle = true;
    const noop = () => {};
    const wa = { initData: 'stub', initDataUnsafe: { user: { id: 1, first_name: 'Тест' } },
      colorScheme: 'dark', themeParams: {}, platform: 'android', version: '8.0',
      isVersionAtLeast: () => true, ready: noop, expand: noop, onEvent: noop, offEvent: noop,
      setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
      HapticFeedback: { impactOccurred: noop }, BackButton: { show: noop, hide: noop, onClick: noop } };
    Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: wa }), set: noop });
    localStorage.setItem('infragram_session_token', 'stub');
  });
  await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
  await page.waitForFunction(() => typeof window.openCRM === "function");
  await page.evaluate(() => openCRM());
  const list = page.locator('#crmList');
  const row = list.getByRole('button', {name:/Проверочный клиент/});
  await row.waitFor({state:'visible'});
  await row.click();
  const card = page.locator('#crmClientBody');
  await card.getByRole('heading', {name:'Проверочный клиент Тестов'}).waitFor({state:'visible'});
  assert.equal(cardView, 'crm-card');
  await card.getByRole('button', {name:'Редактировать'}).click();
  await card.getByLabel('Имя', {exact:true}).fill('Обновлённый клиент');
  await card.getByLabel('Заметка').fill('Договорились созвониться');
  await card.getByRole('button', {name:'Сохранить'}).click();
  await card.getByText('Проверочная ошибка сохранения').waitFor({state:'visible'});
  assert.equal(await card.getByLabel('Имя', {exact:true}).inputValue(), 'Обновлённый клиент');
  assert.equal(await card.getByLabel('Заметка').inputValue(), 'Договорились созвониться');

  failSave = false;
  await card.getByRole('button', {name:'Сохранить'}).click();
  await card.getByText('Изменения сохранены').waitFor({state:'visible'});
  await card.getByRole('heading', {name:'Обновлённый клиент Тестов'}).waitFor({state:'visible'});
  assert.deepEqual(writes, [
    {first_name:'Обновлённый клиент',notes:'Договорились созвониться',expected_updated_at:initialVersion},
    {first_name:'Обновлённый клиент',notes:'Договорились созвониться',expected_updated_at:initialVersion},
  ]);

  await card.getByRole('button', {name:'Редактировать'}).click();
  await card.getByLabel('Заметка').fill('Мой новый черновик');
  contact.notes = 'Изменено другим редактором';
  contact.updated_at = conflictVersion;
  await card.getByRole('button', {name:'Сохранить'}).click();
  await card.getByText(/Ваш черновик на месте/).waitFor({state:'visible'});
  assert.equal(contact.notes, 'Изменено другим редактором');
  await card.getByRole('button', {name:'Сверить с актуальной карточкой'}).click();
  await card.locator('#crmClientStatus').filter({hasText:'Изменено другим редактором'}).waitFor({state:'visible'});
  assert.equal(await card.getByLabel('Заметка').inputValue(), 'Мой новый черновик');
  await card.getByRole('button', {name:'Сохранить'}).click();
  await card.getByText('Изменения сохранены').waitFor({state:'visible'});
  assert.equal(writes.at(-1).expected_updated_at, conflictVersion);
  assert.equal(contact.notes, 'Мой новый черновик');

  await card.getByRole('button', {name:'Сделка и напоминания'}).click();
  await page.locator('#cdBody').getByText('Сумма сделки').waitFor({state:'visible'});
  assert.equal(await page.locator('#cdActions').isVisible(), false);
  await page.evaluate(() => back());
  await page.evaluate(() => back());
  await list.getByRole('button', {name:/Обновлённый клиент/}).waitFor({state:'visible'});
  const search = page.locator('#crmSearch');
  const stale = page.waitForRequest(r => new URL(r.url()).searchParams.get('q') === 'старый');
  await search.fill('старый');
  await stale;
  await search.fill('новый');
  const late = page.waitForResponse(r => new URL(r.url()).searchParams.get('q') === 'старый');
  await late;
  await list.getByRole('button', {name:/Обновлённый клиент/}).waitFor({state:'visible'});
  assert.equal(await list.getByText('Старый ответ').count(), 0);
  assert.deepEqual(listRequests.filter(r => r.q), [{q:'старый',facets:'0'}, {q:'новый',facets:'0'}]);
  await page.locator('#crmTagsBar').getByRole('button', {name:'#первичный'}).waitFor({state:'visible'});
  assert.deepEqual(errors, []);
  console.log('OK: CRM list → card → edit (failed save and retry) → deal → back; stale search ignored');

} finally {
  await browser?.close();
  if (server.listening) await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  fs.rmSync(dir, { recursive: true, force: true });
}
