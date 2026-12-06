// Local browser contract for Workspace reads: simulated HTTP outage, no Telegram calls.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'workspace-recovery-'));
const workspace = { id: 91, name: 'Проверочное пространство', description: 'Стенд', member_count: 1, role: 'owner' };
let failures = 0, workspaceReads = 0, workspaceWrites = 0;
const writes = [];
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname.startsWith('/api/')) {
    const isList = url.pathname === '/api/miniapp/workspaces';
    const isDetail = url.pathname === '/api/miniapp/workspace/91';
    if (url.pathname.startsWith('/api/miniapp/workspace') && req.method !== 'GET' && req.method !== 'HEAD') {
      workspaceWrites++;
    }
    if (url.pathname === '/api/miniapp/workspace' && req.method === 'POST') {
      let raw = '';
      for await (const chunk of req) raw += chunk;
      writes.push(JSON.parse(raw));
      res.writeHead(writes.length === 1 ? 504 : 200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify(writes.length === 1
        ? {error:'Ответ о создании потерян'} : {ok:true, ws_id:workspace.id}));
    }
    let body = { items: [], rows: [], stats: {}, ok: true };
    if (isList || isDetail) {
      workspaceReads++;
      if (failures > 0) {
        failures--;
        res.writeHead(503, { 'Content-Type': 'application/json', 'Retry-After': '2', 'Cache-Control': 'no-store' });
        return res.end(JSON.stringify({ error: 'Рабочие пространства временно недоступны. Повторите через несколько секунд.' }));
      }
      body = isList ? { workspaces: [workspace] }
        : { workspace, members: [{user_id: 1, role: 'owner', first_name: 'Проверочный владелец', is_me: true}], my_role: 'owner', can_invite: false };
    }
    res.writeHead(200, { 'Content-Type': 'application/json' });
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
  await page.waitForFunction(() => typeof window.openWorkspaces === "function");
  failures = 1;
  await page.evaluate(() => openWorkspaces());
  const list = page.locator('#wsList');
  await list.getByText(workspace.name).waitFor({ state: 'visible' });
  assert.equal(workspaceReads, 2, 'GET recovers automatically after one transient error');
  failures = 3; // initial read + two automatic retries
  await list.getByText(workspace.name).click();
  const detail = page.locator('#wsdBody');
  await detail.getByText(/Рабочие пространства временно недоступны/).waitFor({ state: 'visible' });
  assert.equal(workspaceReads, 5);
  await detail.getByRole('button', { name: /Повторить/ }).click();
  await detail.getByText('Проверочный владелец · это вы').waitFor({ state: 'visible' });
  assert.equal(workspaceReads, 6);
  assert.equal(workspaceWrites, 0);
  await page.evaluate(() => { back(); openWsModal(); });
  await page.locator('#wsName').fill('Повтор создания');
  await page.locator('#wsSaveBtn').click();
  await page.locator('#wsErr').waitFor({state:'visible'});
  assert.equal(workspaceWrites, 1, 'a mutation is not retried automatically');
  assert.equal(await page.locator('#wsName').inputValue(), 'Повтор создания');
  await page.locator('#wsSaveBtn').click();
  await page.locator('#wsMbg').waitFor({state:'hidden'});
  assert.equal(workspaceWrites, 2);
  assert.match(writes[0].request_id, /^[a-f0-9-]{36}$/);
  assert.deepEqual(writes[0], writes[1], 'manual retry keeps the original request key');
  assert.deepEqual(errors, []);
  console.log('OK: automatic list recovery, actionable detail error, manual retry with stable write key');
} finally {
  await browser?.close();
  if (server.listening) await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  fs.rmSync(dir, { recursive: true, force: true });
}
