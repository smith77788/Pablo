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
let dealActivity = [
  {activity_label:'Новое касание',created_at:'2026-12-04T12:00:00Z'},
  {activity_label:'Касание без даты',created_at:null},
  {activity_label:'Касание с неверной датой',created_at:'2026-02-30T12:00:00Z'},
  {activity_label:'Касание с нулём',created_at:0},
  {activity_label:'Касание с boolean',created_at:true},
  {activity_label:'Только день',created_at:'2026-12-01'},
  {activity_label:'Без часового пояса',created_at:'2026-12-02T00:00:00'},
  {activity_label:'Неверный час',created_at:'2026-12-02T24:00:00Z'},
];
let dealHistory = [{to_stage:'lead',changed_at:'2026-12-02T00:00:00Z'}];
let failSave = true, cardView = null;
const listRequests = [];
let ticketPause, ticketRequests = 0;
const authAttempts = [];
let pauseSettings, settingsReads = 0, denyEffect = false;
const effectText = "Синтетический результат сравнения CRM";
const settingsWrites = [];
let resolveStale;
const staleGate = new Promise(resolve => { resolveStale = resolve; });
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://local');
  if (url.pathname.startsWith('/api/')) {
    let body = { items: [], rows: [], stats: {}, ok: true };
    let status = 200;
    if (url.pathname === '/api/miniapp/auth') {
      let raw = '';
      for await (const part of req) raw += part;
      const proof = JSON.parse(raw).initData;
      const accepted = proof === 'stub';
      authAttempts.push({proof, accepted});
      if (accepted) body = {token:'fixture-bearer'};
      else { status = 401; body = {error:'Синтетическая подпись недействительна'}; }
    } else if (url.pathname === '/api/miniapp/crm/contacts') {
      const q = url.searchParams.get('q');
      const facets = url.searchParams.get('facets');
      listRequests.push({q, facets});
      if (q === 'старый') {
        await staleGate;
        body = { contacts: [{ ...contact, first_name: 'Старый ответ' }], total: 1, all_tags: [] };
      } else {
        body = { contacts: [{ ...contact, phone: contact.phones[0] }], total: 1, all_tags: contact.tags };
      }
      if (facets === '0') delete body.all_tags;
    } else if (url.pathname === '/api/miniapp/uch/crm/settings') {
      if (req.method === 'POST') {
        let raw = '';
        for await (const part of req) raw += part;
        settingsWrites.push({auth:req.headers.authorization,data:JSON.parse(raw)});
        body = {ok:true};
      } else {
        settingsReads++;
        const pause = pauseSettings;
        if (pause) { pause.started(); await pause.done; }
        if (denyEffect) {
          status = 403;
          body = {paywall:true,message:'Синтетический отказ'};
        } else {
          body = {effect:[effectText],morning_plan:false,reply_nudge:true,holdout_pct:0,
                  reply_target_min:15,minute_cost:null,owner_currency:'UAH'};
        }
      }
    } else if (url.pathname === '/api/miniapp/uch/crm/pipeline') {
      body = {stages: [{stage:'lead', count:1}, {stage:'won', count:1}]};
    } else if (url.pathname === '/api/miniapp/url_ticket') {
      let raw = '';
      for await (const part of req) raw += part;
      const purpose = JSON.parse(raw).path;
      // A background stream ticket is not an export request and must not
      // satisfy a test's intentionally held export request.
      if (purpose === '/api/miniapp/uch/export/csv') {
        ticketRequests++;
        const pause = ticketPause;
        if (pause) { pause.started(); await pause.done; }
      }
      body = {ticket:'fixture-ticket'};
    } else if (url.pathname === '/api/miniapp/events') {
      // Keep the unrelated signed SSE connection realistic and open.
      res.writeHead(200, {'Content-Type':'text/event-stream','Cache-Control':'no-store'});
      res.write(': synthetic stream\n\n');
      return;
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
      body = { crm: {stage:'lead'}, activity: dealActivity, history: dealHistory };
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
  const width = Number(process.env.CRM_FIXTURE_WIDTH || '390');
  const page = await browser.newPage({ viewport: { width, height: 844 }, isMobile: true });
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
      HapticFeedback: { impactOccurred: noop }, BackButton: { show: noop, hide: noop, onClick: noop },
      openLink: url => { window.fixtureExportUrl = url; } };
    Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: wa }), set: noop });
    localStorage.setItem('infragram_session_token', 'stub');
  });
  await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
  await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await page.locator('#t-more').click();
  // «Разделы» открываются пятью сценариями; плитка каталога — за «Все разделы».
  if (await page.locator('#s-more.focus').count()) await page.locator('#moreAllToggle').click();
  const sales = page.locator('#s-more #moreCatBar').getByText('Продажи', {exact:true});
  if (await sales.count()) await sales.click();
  await page.locator('#s-more .mgmt-tile[onclick="openCrmHub()"]').click();
  const list = page.locator('#crmList');
  const row = list.getByRole('button', {name:/Проверочный клиент/});
  await row.waitFor({state:'visible'});
  const nextSlice = () => page.waitForResponse(r => new URL(r.url()).pathname === '/api/miniapp/crm/contacts');
  const active = nextSlice();
  await page.locator('#crmSummary').getByRole('button', {name:/В работе/}).click();
  const activeParams = new URL((await active).url()).searchParams;
  assert.equal(activeParams.get('stage'), '__open__');
  assert.equal(activeParams.get('open'), '1');
  assert.equal(activeParams.has('in_crm'), false);
  await page.locator('#crmTools').getByRole('button', {name:'Ещё: выгрузка и настройки CRM'}).click();
  await page.getByRole('button', {name:'Выгрузить CSV'}).click();
  await page.waitForFunction(() => !!window.fixtureExportUrl);
  const exported = new URL(await page.evaluate(() => window.fixtureExportUrl));
  assert.equal(exported.pathname, '/api/miniapp/uch/export/csv');
  assert.equal(exported.searchParams.get('crm_stage'), '__open__');
  assert.equal(exported.searchParams.get('open'), '1');
  assert.equal(exported.searchParams.has('in_crm'), false);
  const allPipeline = nextSlice();
  await page.locator('#crmStageBar').getByRole('button', {name:/В воронке/}).click();
  const allParams = new URL((await allPipeline).url()).searchParams;
  assert.equal(allParams.get('in_crm'), '1');
  assert.equal(allParams.has('stage'), false);
  assert.equal(allParams.has('open'), false);
  const reset = nextSlice();
  await page.locator('#crmStageBar').getByRole('button', {name:'Все', exact:true}).click();
  await reset;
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

  const deal = card.locator('#crmClientDeal');
  await deal.getByLabel('Сумма сделки', {exact:true}).waitFor({state:'visible'});
  await deal.getByLabel('Дата и время напоминания').waitFor({state:'visible'});
  assert.equal(await deal.getByRole('button', {name:'Лид', exact:true}).getAttribute('aria-pressed'), 'true');
  // Mixed, malformed and missing dates are not epoch timestamps; retain supplied rows.
  assert.match(await deal.locator('.crm-path').textContent(), /Недостаточно дат/);
  assert.equal(await deal.locator('.crm-pause').count(),0);
  assert.equal(await deal.getByText('Дата неизвестна',{exact:true}).count(),7);
  assert.equal(await deal.getByText('Касание без даты',{exact:true}).count(),1);
  const refreshDeal = async (activity, history=[]) => {
    dealActivity=activity; dealHistory=history;
    await page.evaluate(()=>crmAct('deal',crmClient));
  };
  const dated=(label,created_at)=>({activity_label:label,created_at});
  const beforeRewindWrites=writes.length;
  await refreshDeal([dated('Новое','2026-12-04T12:00:00Z'),dated('Старое','2026-12-02T00:00:00Z')]);
  assert.match(await deal.locator('.crm-path').textContent(),/По показанным событиям/);
  assert.doesNotMatch(await deal.locator('.crm-path').textContent(),/Самый длинный/);
  assert.equal(await deal.locator('.crm-pause').count(),0);
  await refreshDeal([dated('Новое','2026-12-05 00:00:00+00:00'),dated('Старое','2026-12-02T00:00:00+00:00')]);
  assert.match(await deal.locator('.crm-path').textContent(),/Самый длинный интервал: 3 дн/);
  assert.equal(await deal.locator('.crm-pause-top').count(),1);
  await refreshDeal([dated('Совпадение 1','2026-12-05T00:00:00Z'),dated('Совпадение 2','2026-12-05T00:00:00Z')]);
  assert.match(await deal.locator('.crm-path').textContent(),/0 дн/);
  assert.equal(await deal.locator('.crm-pause').count(),0);
  const ten=Array.from({length:10},(_,i)=>dated('Событие '+i,new Date(Date.UTC(2026,11,20-i)).toISOString()));
  await refreshDeal([...ten,dated('Скрытое старое событие','2010-01-01T00:00:00Z')]);
  assert.match(await deal.locator('.crm-path').textContent(),/9 дн/);
  assert.equal(await deal.getByText('Скрытое старое событие',{exact:true}).count(),0);
  assert.equal(await deal.locator('.crm-pause').count(),0);
  await refreshDeal([dated('Без даты',null),dated('Плохая дата','invalid')]);
  assert.match(await deal.locator('.crm-path').textContent(),/Недостаточно дат/);
  assert.equal(await deal.locator('.crm-pause').count(),0);
  await refreshDeal([]);
  assert.equal(await deal.getByText('Касаний пока нет.',{exact:true}).count(),1);
  assert.equal(writes.length,beforeRewindWrites);

  assert.equal(await page.locator('#cdActions').isVisible(), false);
  await page.evaluate(() => back());
  await list.getByRole('button', {name:/Обновлённый клиент/}).waitFor({state:'visible'});
  const search = page.locator('#crmSearch');
  const query = q => event => {
    const url = new URL(event.url());
    return url.pathname === '/api/miniapp/crm/contacts' && url.searchParams.get('q') === q;
  };
  const stale = page.waitForRequest(query('старый'));
  await search.fill('старый');
  await stale;
  const current = page.waitForResponse(query('новый'));
  await search.fill('новый');
  await (await current).finished();
  await list.getByRole('button', {name:/Обновлённый клиент/}).waitFor({state:'visible'});
  const late = page.waitForResponse(query('старый'));
  resolveStale();
  await (await late).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await list.getByRole('button', {name:/Обновлённый клиент/}).waitFor({state:'visible'});
  assert.equal(await list.getByText('Старый ответ').count(), 0);
  assert.deepEqual(listRequests.filter(r => r.q), [{q:'старый',facets:'0'}, {q:'новый',facets:'0'}]);
  await page.locator('#crmTagsBar').getByRole('button', {name:'#первичный'}).waitFor({state:'visible'});
  for (const retire of [
    () => { back(); openCRM(); },
    () => { tg.initData = 'other-test-proof'; _editorAuth(); }
  ]) {
    let ticketStarted, releaseTicket;
    const started = new Promise(r => { ticketStarted = r; });
    const done = new Promise(r => { releaseTicket = r; });
    ticketPause = {started:ticketStarted, done};
    try {
      await page.evaluate(() => {
        window.fixtureExportUrl = null;
        window.fixtureExportDone = crmAct('more');
      });
      await page.getByRole('button', {name:'Выгрузить CSV'}).click();
      let deadline;
      try {
        await Promise.race([started, new Promise((_, reject) => {
          deadline = setTimeout(() => reject(Error('CSV ticket request did not start')), 5000);
        })]);
      } finally { clearTimeout(deadline); }
      await page.evaluate(retire);
      releaseTicket();
      await page.evaluate(() => window.fixtureExportDone);
      assert.equal(await page.evaluate(() => window.fixtureExportUrl), null,
        'retired CRM export opened a file');
    } finally {
      releaseTicket();
      ticketPause = null;
    }
  }
  // SSE retry may renew in the background. Exercise the same real auth path
  // explicitly: this proof must remain unaccepted before testing the action.
  assert.equal(await page.evaluate(async () => {
    await _reAuthInFlight;
    await _reAuth();
    return _deviceProof === _editorProof();
  }), false, 'fixture accepted an intentionally unaccepted proof');
  assert.ok(authAttempts.some(a => a.proof === 'other-test-proof' && !a.accepted),
    'the replacement proof was not exercised against the fixture auth endpoint');
  const beforeMismatch = ticketRequests;
  await page.evaluate(() => {
    window.fixtureExportUrl = null;
    window.fixtureExportDone = crmAct('more');
  });
  await page.getByRole('button', {name:'Выгрузить CSV'}).click();
  await page.evaluate(() => window.fixtureExportDone);
  assert.equal(ticketRequests, beforeMismatch, 'unaccepted proof requested an export');
  assert.equal(await page.evaluate(() => window.fixtureExportUrl), null);
  await page.evaluate(() => { tg.initData = 'stub'; _editorAuth(); });
  await page.locator('#crmTools').getByRole('button', {name:'Ещё: выгрузка и настройки CRM'}).click();
  await page.getByRole('button', {name:'Выгрузить CSV'}).click();
  await page.waitForFunction(() => !!window.fixtureExportUrl);
  await page.evaluate(() => {
    const dispatch = crmAct;
    window.crmAct = (...args) => {
      const result = dispatch(...args);
      if (args[0] === 'more') window.fixtureSettingsDone = result;
      return result;
    };
  });
  const startSettings = async () => {
    await page.locator('#crmTools').getByRole('button', {name:'Ещё: выгрузка и настройки CRM'}).click();
    await page.locator('.mbg.show').getByRole('button', {name:/Настройки CRM$/}).click();
  };
  const settingsPrice = async () => {
    await startSettings();
    await page.getByRole('button', {name:/^(✓ )?Присылать$/}).click();
    await page.getByRole('button', {name:/^(✓ )?Напоминать$/}).click();
    await page.getByRole('button', {name:/^(✓ )?Проверять$/}).click();
    await page.locator('#_apf').fill('17');
    await page.locator('#_apo').click();
    await page.locator('#_apf').fill('9');
  };
  await settingsPrice();
  await page.evaluate(() => { tg.initData = 'unaccepted-settings-proof'; _editorAuth(); });
  await page.locator('#_apo').click();
  await page.evaluate(() => window.fixtureSettingsDone);
  assert.equal(settingsWrites.length, 0, 'stale settings dialog sent a write');
  await page.evaluate(() => { tg.initData = 'stub'; _editorAuth(); });

  let settingsStarted, releaseSettings, settingsDeadline;
  const settingStart = new Promise(r => { settingsStarted = r; });
  const settingDone = new Promise(r => { releaseSettings = r; });
  pauseSettings = {started:settingsStarted,done:settingDone};
  try {
    await startSettings();
    await Promise.race([settingStart, new Promise((_, reject) => {
      settingsDeadline = setTimeout(() => reject(Error('No CRM settings request')), 5000);
    })]);
    await page.evaluate(() => { back(); openCRM(); });
    releaseSettings();
    // The old dialog chain must settle, not open a prompt in the new visit.
    await page.evaluate(() => Promise.race([window.fixtureSettingsDone, new Promise((_, reject) => {
      setTimeout(() => reject(Error('old CRM settings did not settle')), 3000);
    })]));
    assert.equal(await page.getByRole('dialog', {name:'Утренний план в 9:00'}).isVisible(), false);
  } finally {
    clearTimeout(settingsDeadline);
    pauseSettings = null;
    releaseSettings();
  }

  await settingsPrice();
  await page.locator('#_apo').click();
  await page.evaluate(() => window.fixtureSettingsDone);
  assert.deepEqual(settingsWrites, [{auth:'Bearer fixture-bearer', data:{
    morning_plan:true,reply_nudge:true,holdout_pct:10,reply_target_min:17,
    minute_cost:9,minute_cost_currency:'UAH'
  }}]);
  const startEffect = async () => {
    await page.locator('#crmTools').getByRole('button', {name:'Ещё: выгрузка и настройки CRM'}).click();
    await page.getByRole('button', {name:/Польза подсказок CRM$/}).click();
  };
  let effectStarted, releaseEffect, effectTimer;
  pauseSettings = {started:null, done:new Promise(r => { releaseEffect = r; })};
  const effectStart = new Promise(r => { effectStarted = r; });
  pauseSettings.started = effectStarted;
  try {
    await startEffect();
    await Promise.race([effectStart, new Promise((_, reject) => {
      effectTimer = setTimeout(() => reject(Error('No CRM effect request')), 5000);
    })]);
    await page.evaluate(() => { back(); openCRM(); });
    releaseEffect();
    const outcome = await Promise.race([
      page.evaluate(() => Promise.resolve(window.fixtureSettingsDone).then(() => 'settled')),
      page.getByText(effectText, {exact:true}).waitFor({state:'visible', timeout:4000}).then(() => 'stale')
    ]);
    assert.equal(outcome, 'settled', 'retired CRM effect opened a modal in the new visit');
    assert.equal(await page.getByText(effectText, {exact:true}).isVisible(), false);
  } finally {
    clearTimeout(effectTimer);
    releaseEffect();
    pauseSettings = null;
  }
  const beforeEffect = settingsReads;
  await page.evaluate(() => { tg.initData = 'unaccepted-effect-proof'; _editorAuth(); });
  await startEffect();
  await page.evaluate(() => window.fixtureSettingsDone);
  assert.equal(settingsReads, beforeEffect, 'unaccepted proof requested CRM effect');
  await page.evaluate(() => { tg.initData = 'stub'; _editorAuth(); });
  await startEffect();
  await page.getByText(effectText, {exact:true}).waitFor({state:'visible'});
  await page.getByRole('button', {name:'Понятно'}).click();
  await page.evaluate(() => window.fixtureSettingsDone);
  assert.equal(settingsReads, beforeEffect + 1, 'accepted effect read missing or duplicated');
  assert.equal(settingsWrites.length, 1, 'effect read triggered a settings write');
  await page.locator('#crmTools').getByRole('button', {name:'Ещё: выгрузка и настройки CRM'}).click();
  await page.getByRole('button', {name:/Загрузить старые переписки$/}).click();
  // Загрузка теперь в окне модуля crm_tools.js: инструкция и выбор файла, закрывается ✕.
  await page.getByText(/Telegram Desktop.+Личные чаты.+result\.json/).waitFor({state:'visible'});
  assert.equal(await page.locator('input[type=file]._ctzf').count(), 1, 'import sheet has no file picker');
  await page.locator('[aria-labelledby="_ctt"] .modal-x').click();
  await page.evaluate(() => window.fixtureSettingsDone);
  assert.equal(settingsWrites.length, 1, 'opening import instructions wrote a CRM setting');
  await page.evaluate(() => {
    const fetchOriginal = window.fetch;
    window.fixturePaywallCalls = 0;
    window.showPaywall = () => { window.fixturePaywallCalls++; };
    window.fetch = async (...args) => {
      const res = await fetchOriginal(...args);
      if (window.fixtureDefer403 && res.status === 403 &&
          res.url.endsWith('/api/miniapp/uch/crm/settings')) {
        const json = res.json.bind(res);
        res.json = async () => {
          await new Promise(r => { window.fixtureFinish403 = r; });
          return json();
        };
      }
      return res;
    };
    window.fixtureDefer403 = true;
  });
  denyEffect = true;
  await startEffect();
  await page.waitForFunction(() => typeof window.fixtureFinish403 === 'function');
  await page.evaluate(() => { back(); openCRM(); window.fixtureFinish403(); });
  await page.evaluate(() => window.fixtureSettingsDone);
  assert.equal(await page.evaluate(() => window.fixturePaywallCalls), 0,
    'late scoped denial triggered a global paywall');
  await page.evaluate(() => { window.fixtureDefer403 = false; });
  await startEffect();
  await page.evaluate(() => window.fixtureSettingsDone);
  assert.equal(await page.evaluate(() => window.fixturePaywallCalls), 1,
    'current denial no longer triggers the normal paywall');
  denyEffect = false;
  assert.deepEqual(errors, []);
  console.log('OK '+width+'px: active CSV, scoped late ticket and recovery, edit conflict/retry, settings scope and recovery, stale search');

} finally {
  await browser?.close();
  if (server.listening) await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  fs.rmSync(dir, { recursive: true, force: true });
}
