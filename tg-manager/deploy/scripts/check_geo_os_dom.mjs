// Экран «Проект сети» (screens/geo_os*.js) на 320 px. Данные готовит
// tests/test_geo_os_dom.py настоящим ядром; внешние запросы закрыты.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { LAUNCH, chromiumOf } from './_chrome.mjs';
import { serveSyntheticMiniApp } from './_synthetic_miniapp.mjs';

const data = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  const page = await browser.newPage({viewport: {width: Number(process.argv[3] || 320), height: 640}, hasTouch: true});
  const errors = [], calls = [];
  page.setDefaultTimeout(8000);
  page.on('pageerror', e => errors.push(e.message));
  let newer = false, approval = null;
  const url = await serveSyntheticMiniApp(page, 'mini_app', (u, req) => {
    if (u.pathname.endsWith('/auth')) return {token: 'synthetic', user_id: 1};
    if (!u.pathname.includes('/geo_os/')) return {};
    const step = u.pathname.split('/geo_os/')[1], body = req.postDataJSON() || {};
    calls.push({step, method: req.method(), body});
    if (step === 'projects') return {projects: [{id: 7, name: 'Сеть', head_no: 1, places: 3, components: 2}]};
    if (step === '7/view') return {...(body.design ? newer ? data.newer : data.draft : data.saved), approval};
    if (step === '7/resource') return data.resource;
    if (step === '7/advice') return data.advice;
    if (step === '7/simulate') return data.simulate;
    if (step === '7/ask') {
      const n = calls.filter(c => c.step === '7/ask').length;
      return n === 1 ? {ok: false, privacy_blocked: true, answer: '', refs: [], dropped_refs: 0}
        : n === 2 ? {ok: true, privacy_blocked: true, answer: 'НЕ ПОКАЗЫВАТЬ', refs: []}
        : {ok: false, answer: '', refs: [], dropped_refs: 0};
    }
    if (step === '7/approve') return {approval: approval = {id: 5, version_no: 1, status: 'approved', addresses: body.addresses, approved_at: new Date().toISOString(), plans: []}};
    if (step === '7/launch') return {operations: []};
    return {};
  });
  // Встречная правка: сервер отвечает 409, а версия уже следующая.
  await page.route('**/api/miniapp/geo_os/7', route => {
    calls.push({step: '7', method: route.request().method(), body: route.request().postDataJSON()});
    if (newer) return route.fulfill({json: {version_no: 3, unchanged: false}});
    newer = true;
    return route.fulfill({status: 409, json: {error: 'Проект уже изменили в другом месте.', code: 'edit_conflict'}});
  });
  await page.addInitScript(() => {
    const off = () => {}, button = new Proxy({}, {get: () => off, set: () => true});
    const app = {initData: 'synthetic', initDataUnsafe: {user: {id: 1}}, version: '8.0', platform: 'android', colorScheme: 'dark',
                 themeParams: {}, MainButton: button, BackButton: button, SettingsButton: button, HapticFeedback: button};
    Object.defineProperty(window, 'Telegram', {get: () => ({WebApp: new Proxy(app, {get: (t, k) => k in t ? t[k] : off, set: () => true})})});
  });
  await page.goto(url, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => window.__appBooted === true);
  await page.evaluate(() => { window.askConfirm = () => Promise.resolve(window.__yes === true); openGeoOs(); });
  const tap = async (text, root = '.screen.show, .mbg.show, #goBar') =>
    page.locator(root).locator('button:visible, .ui-btn:visible', {hasText: text}).first().click();
  const ready = () => page.waitForFunction(() => !document.querySelector('#s-geoproject.is-busy, #s-geoproject .spin-wrap'));
  const fits = async name => assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll('.screen.show .sub-sb *, .mbg.show .modal *, #goBar:not([hidden]) *')]
    .filter(e => { const r = e.getBoundingClientRect(); return r.width && (r.right > innerWidth + 1 || r.left < -1); })
    .map(e => e.tagName + ' ' + (e.textContent || '').trim().slice(0, 40))), [], name + ': обрезано');

  await tap('Сеть');
  await page.waitForSelector('.go-graph');
  assert.equal(await page.locator('.go-graph .go-node').count(), 3, 'центр и две страны');
  await fits('карта');

  // От состояния — к причине.
  await tap('Неизвестно');
  await page.locator('.go-list .go-row').first().click();
  await page.waitForSelector('#goNodeMore .go-actions');
  assert.match(await page.locator('.go-proof').innerText(), /ответа Telegram нет/);
  await fits('карточка');
  await page.evaluate(() => closeModal('goMbg'));

  // Правка живёт в черновике и переживает закрытие экрана.
  await page.evaluate(ref => goSetting(goAddr(ref), 'name'), 'res:ru:moscow/news');
  await page.fill('#goValue', 'Столица');
  await tap('Применить');
  await ready();
  const sent = calls.filter(c => c.step === '7/view').at(-1).body.design;
  assert.equal(sent.overrides['res:ru:moscow/news'].settings.name, 'Столица');
  await page.evaluate(() => openGeoProject(7));
  await ready();
  assert.ok(await page.locator('#goBar').isVisible(), 'черновик не потерян');
  await fits('черновик');

  // Встречная правка: ничего не перезаписано, разница показана, выбор за человеком.
  await tap('Сохранить');
  await page.waitForSelector('#goMbg.show .ui-alert');
  assert.match(await page.locator('#goSheetBody').innerText(), /версия 2/);
  assert.equal(calls.filter(c => c.method === 'PUT').length, 1);
  assert.equal(calls.find(c => c.method === 'PUT').body.base_no, 1);
  await tap('Сохранить версию 3');
  await page.waitForFunction(() => !document.querySelector('#goMbg.show'));
  await ready();
  assert.equal(calls.filter(c => c.method === 'PUT').at(-1).body.base_no, 2);
  assert.equal(await page.evaluate(() => localStorage.getItem('geo_os_draft_7')), null);

  // Подтверждение — ровно выбранная партия, запуск — отдельно и только после согласия.
  await tap('План');
  await fits('план');
  await tap('Подтвердить');
  await page.waitForSelector('text=Запустить создание');
  assert.deepEqual(calls.find(c => c.step === '7/approve').body, {digest: data.saved.plan.digest, addresses: data.saved.scout.addresses});
  await tap('Запустить создание');
  await page.waitForTimeout(200);
  assert.equal(calls.some(c => c.step === '7/launch'), false, 'без согласия запуска нет');
  await page.evaluate(() => { window.__yes = true; });
  await tap('Запустить создание');
  await page.waitForTimeout(300);
  assert.deepEqual(calls.filter(c => c.step === '7/launch').map(c => c.body), [{approval_id: 5}]);

  await tap('Проверка');
  await tap('Проиграть сценарии');
  await page.waitForSelector('#goScenarios .go-fold');
  assert.equal(await page.locator('#goScenarios .go-fold').count(), 7);
  await fits('проверка');
  await page.fill('#goAsk', 'Синтетический вопрос');
  await tap('Спросить');
  await page.waitForFunction(() => /Локальная модель недоступна/.test(document.querySelector('#goAnswer')?.textContent || ''));
  assert.match(await page.locator('#goAnswer').innerText(), /внешн/i);
  await fits('приватный отказ');
  await tap('Спросить');
  await page.waitForFunction(() => /Локальная модель недоступна/.test(document.querySelector('#goAnswer')?.textContent || ''));
  assert.doesNotMatch(await page.locator('#goAnswer').innerText(), /НЕ ПОКАЗЫВАТЬ/);
  await tap('Спросить');
  await page.waitForFunction(() => /Модель сейчас не отвечает/.test(document.querySelector('#goAnswer')?.textContent || ''));
  assert.doesNotMatch(await page.locator('#goAnswer').innerText(), /внешн/i);
  await tap('Сборка');
  await tap('Компоненты');
  assert.equal(await page.locator('.go-part').count(), 2);
  await fits('сборка');

  // Сеть уже создана: правка идёт отдельной партией и честно называет цену.
  Object.assign(data, {saved: data.built}); approval = null; calls.length = 0;
  await page.evaluate(() => openGeoProject(7, 'map'));
  await ready();
  await tap('Проверить в Telegram');
  await page.waitForTimeout(200);
  assert.equal(calls.filter(c => c.step === '7/verify').length, 1);
  await page.evaluate(() => openGeoProject(7, 'plan'));
  await ready();
  await tap('Изменить: 1');
  await fits('правки');
  assert.match(await page.locator('#s-geoproject-body').innerText(), /«Старое <i>имя<\/i>» → /);
  await tap('Подтвердить: 1');
  await page.waitForSelector('text=Запустить правки');
  assert.deepEqual(calls.find(c => c.step === '7/approve').body.addresses, ['res:ru:moscow/news']);
  const asked = await page.evaluate(async () => {
    let text = ''; window.askConfirm = t => { text = t; return Promise.resolve(false); };
    await goLaunch(5); return text;
  });
  assert.match(asked, /Изменить в Telegram ресурсов: 1\?.*сменится адрес/);
  assert.doesNotMatch(asked, /Создать/);
  assert.equal(calls.some(c => c.step === '7/launch'), false);

  // Пустой проект начинается с готовой сети в одно нажатие.
  data.saved = data.draft = data.newer = data.empty; approval = null; calls.length = 0;
  await page.evaluate(() => openGeoProject(7, 'design'));
  await ready();
  await tap('Компоненты');
  await tap('Новости и чат');
  await ready();
  assert.deepEqual(calls.filter(c => c.step === '7/view').at(-1).body.design.components.map(c => [c.key, c.needs]), [['news', []], ['chat', ['news']]]);

  assert.equal(await page.evaluate(() => window.__xss), undefined, 'разметка из названия исполнилась');
  assert.deepEqual(errors, []);
  console.log('geo_os dom: ok');
} finally { await browser.close(); }
