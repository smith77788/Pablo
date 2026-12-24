// Экран «Прямые приглашения» в Chromium на синтетических данных: ширины 320/390/430,
// быстрое переключение карточек, потерянный ответ, таймаут, доступность.
// SHOTS=<папка> сохраняет снимки. Сборка — та же ленивая, что отдаёт сервер.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test, before, after} from 'node:test';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const SHOTS = process.env.SHOTS || '';
let temp, browser;
before(async () => {
  temp = fs.mkdtempSync(path.join(os.tmpdir(), 'direct-invite-'));
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root, 'mini_app'), temp], {cwd: root});
  browser = await (await chromiumOf()).launch(LAUNCH);
});
after(async () => { await browser?.close(); if (temp) fs.rmSync(temp, {recursive: true, force: true}); });

const T = 1766500000;
const channel = {id: 777, title: 'Клуб читателей с очень длинным названием без_пробелов_вообще_и_совсем', username: 'club'};
const base = {channel, account: 'Анна', created_at: T, running: false, missing: '', step: '', question: null, component: '',
  component_label: '', as_of: null, pivots: [], possible: [], chain_ok: true, renewed: false, digest: 'a1b2c3d4e5f6',
  consent: {from: 'owner', source: 'Слова владельца', at: T, note: 'Попросил добавить в переписке 20 декабря'}};
const compiled = {seq: 1, at: T, kind: 'compiled', text: 'Приглашение собрано. Менять его нельзя, можно только отозвать', decisive: false};
function fixtures() {
  return {
    1: {...base, id: 1, person: 'reader_one', status: 'planned', label: 'Готово к отправке', why: 'Ещё ничего не отправлялось',
        actions: ['send', 'withdraw'], history: [compiled]},
    2: {...base, id: 2, person: 'reader_with_a_very_long_name_32x', status: 'unknown', label: 'Неизвестно',
        why: 'Приглашение отправлялось, но ответа нет. Сейчас человека в чате нет', component: 'network', component_label: 'Связь',
        missing: 'Возможно: запрос не дошёл, человек добавлен и вышел, Telegram отказал', step: 'Прочитать журнал действий чата', question: 'log',
        as_of: T + 60, pivots: [3, 4], actions: ['check', 'repeat', 'withdraw'],
        history: [compiled, {seq: 2, at: T + 5, kind: 'probe', text: 'Telegram ответил: человека в чате нет', decisive: false},
          {seq: 3, at: T + 6, kind: 'dispatch', text: 'Начали отправку приглашения', decisive: true},
          {seq: 4, at: T + 60, kind: 'probe', text: 'Telegram ответил: человека в чате нет', decisive: true}]},
    3: {...base, id: 3, person: 'reader_three', status: 'confirmed', label: 'В чате, добавили вы',
        why: 'Вступил после вашего приглашения, до него в чате не был', as_of: T + 9, pivots: [2, 3, 4], actions: [],
        history: [compiled, {seq: 4, at: T + 9, kind: 'probe', text: 'Telegram подтвердил: человек в чате', decisive: true}]},
  };
}

async function open(t, width, api, shots = false) {
  const ctx = await browser.newContext({viewport: {width, height: 860}, isMobile: true, hasTouch: true, serviceWorkers: 'block',
    deviceScaleFactor: shots ? 2 : 1, timezoneId: 'UTC'});
  t.after(() => ctx.close());
  const p = await ctx.newPage();
  p.setDefaultTimeout(6000);
  const errors = [];
  // Служебный кадр-песочница страницы не имеет service worker: это не ошибка экрана.
  p.on('pageerror', e => { if (!e.message.includes('sandboxed')) errors.push(e.message); });
  await p.route('**/*', async r => {
    const req = r.request(), u = new URL(req.url()), route = u.pathname;
    if (route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType: 'application/javascript', body: ''});
    if (u.hostname !== 'fixture.invalid') return r.abort();
    if (route === '/api/miniapp/auth') return r.fulfill({json: {token: 'offline-owner'}});
    if (route.startsWith('/api/miniapp/direct_invites')) return api(r, req.method(), route.slice('/api/miniapp/direct_invites'.length), req.postDataJSON());
    if (route.startsWith('/api/')) return r.fulfill({json: {ok: true, rows: [], items: [], stats: {}, accounts: [], bots: [], channels: []}});
    const f = path.resolve(temp, route.replace(/^\/miniapp\//, '') || 'index.html');
    if (!f.startsWith(temp + path.sep) || !fs.existsSync(f) || !fs.statSync(f).isFile()) return r.fulfill({status: 404});
    return r.fulfill({path: f});
  });
  await p.addInitScript(width => {
    if (window.top !== window.self) return;
    window.__lzNoIdle = true;
    window.__confirms = [];
    const noop = () => {};
    const wa = {initData: 'fixture', initDataUnsafe: {user: {id: 1}}, colorScheme: width === 320 ? 'light' : 'dark', themeParams: {},
      platform: 'android', version: '8.0', ready: noop, expand: noop, onEvent: noop, offEvent: noop, setHeaderColor: noop,
      setBackgroundColor: noop, HapticFeedback: {impactOccurred: noop, notificationOccurred: noop},
      showConfirm: (m, cb) => { window.__confirms.push(m); cb(true); }, BackButton: {show: noop, hide: noop, onClick: noop}};
    Object.defineProperty(window, 'Telegram', {get: () => ({WebApp: wa}), set: noop});
  }, width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content: '*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(() => window.loadSummary?.request > 0 && !window.loadSummary.pending);
  return {p, errors};
}

const screen = (p, sid) => p.locator(`#${sid}.show`);
const button = (p, sid, name) => screen(p, sid).getByRole('button', {name, exact: true});

async function layout(p, sid, width) {
  const bad = await p.evaluate(([sid, width]) => {
    const root = document.getElementById(sid), out = [];
    if (root.scrollWidth > width) out.push('экран шире окна: ' + root.scrollWidth);
    for (const el of root.querySelectorAll('.di-body *')) {
      const r = el.getBoundingClientRect();
      if (r.width && (r.right > width + 0.5 || r.left < -0.5)) out.push('за краем: ' + el.className + ' ' + el.textContent.slice(0, 30));
      if (el.matches('button,select,input:not([type=checkbox]),textarea') && r.width && r.height < 43) out.push('мелкая цель: ' + el.textContent.slice(0, 30));
      if (el.matches('input,select,textarea') && !el.labels?.length) out.push('без подписи: ' + el.id);
      if (el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflow === 'visible' && el.clientWidth && getComputedStyle(el).display !== 'inline') out.push('текст вылезает: ' + el.textContent.slice(0, 30));
    }
    return out;
  }, [sid, width]);
  assert.deepEqual(bad, [], `${sid} на ${width}`);
}
async function shot(p, name, width) {
  if (SHOTS) await p.screenshot({path: path.join(SHOTS, `${name}-${width}.png`)});
}

for (const width of [320, 390, 430]) test(`${width}: список, карточка, повтор, новое приглашение`, async t => {
  const db = fixtures(), posts = [];
  let saved = 0;
  const {p, errors} = await open(t, width, (r, method, route, body) => {
    if (method === 'POST') posts.push([route, body]);
    if (route === '') return r.fulfill({json: {items: Object.values(db).reverse(), next: null}});
    if (route === '/channels') return r.fulfill({json: {channels: [{id: 777, title: channel.title, username: 'club', account: 'Анна'}], max_people: 20}});
    if (route === '/compile') {
      const items = body.people.map((x, row) => {
        const problems = x.consent_note ? [] : [{code: 'no_consent', level: 'error', text: 'Не указано, почему человек ждёт приглашения', fix: 'Напишите, где и когда он согласился'}];
        const ready = !problems.length, id = ready && body.save ? 10 + saved++ : null;
        if (id) db[id] = {...db[1], id, person: x.person.replace('@', '')};
        return {row, person: x.person, ready, problems, id, open_id: null, consent: ready ? base.consent : null};
      });
      return r.fulfill({json: {ok: true, items}});
    }
    if (route === '/run') { for (const id of body.ids) db[id] = {...db[id], running: true, actions: ['withdraw']}; return r.fulfill({json: {ok: true, op_id: 5}}); }
    const [, id, act] = route.split('/');
    if (act === 'repeat') db[id] = {...db[id], status: 'planned', label: 'Готово к отправке', actions: ['send', 'withdraw']};
    return r.fulfill({json: {ok: true, invite: db[id]}});
  }, !!SHOTS);

  await p.evaluate(() => openMassInvite());
  await screen(p, 's-massinvite').getByRole('tab', {name: /Прямые/}).click();
  await screen(p, 's-directinvite').getByText('reader_three').waitFor();
  await layout(p, 's-directinvite', width);
  await shot(p, 'list', width);

  await screen(p, 's-directinvite').getByText('reader_with_a_very_long_name_32x').click();
  const one = screen(p, 's-directinvite-one');
  await one.getByText('Возможно: запрос не дошёл', {exact: false}).waitFor();
  assert.equal(await one.locator('.is-key').count(), 2);
  assert.equal(await button(p, 's-directinvite-one', 'Отправить приглашение').count(), 0, 'при неизвестном итоге отправки нет');
  await layout(p, 's-directinvite-one', width);
  await shot(p, 'unknown', width);
  await button(p, 's-directinvite-one', 'Пригласить ещё раз').click();
  assert.equal(await p.evaluate(() => document.activeElement.id), 'diRepeatNote');
  await button(p, 's-directinvite-one', 'Разрешить повтор').click();
  assert.equal(posts.length, 0, 'без объяснения повтор не уходит');
  await p.locator('#diRepeatNote').fill('Сам написал, что просит вернуть');
  await layout(p, 's-directinvite-one', width);
  await button(p, 's-directinvite-one', 'Разрешить повтор').click();
  await button(p, 's-directinvite-one', 'Отправить приглашение').waitFor();
  assert.deepEqual(posts.pop(), ['/2/repeat', {note: 'Сам написал, что просит вернуть'}]);
  await p.evaluate(() => back());

  await button(p, 's-directinvite', 'Новое приглашение').click();
  await p.locator('#diChannel').selectOption('777');
  await p.locator('#diPerson0').fill('@new_reader');
  await button(p, 's-directinvite-new', 'Проверить').click();
  await screen(p, 's-directinvite-new').getByText('Не указано, почему человек ждёт приглашения', {exact: false}).waitFor();
  assert.equal(await p.locator('#diPerson0').getAttribute('aria-invalid'), 'true');
  assert.equal(await button(p, 's-directinvite-new', 'Сохранить и отправить').count(), 0);
  await layout(p, 's-directinvite-new', width);
  await shot(p, 'compose', width);
  await p.locator('#diNote0').fill('Попросил в переписке');
  await button(p, 's-directinvite-new', 'Проверить').click();
  await button(p, 's-directinvite-new', 'Сохранить и отправить').waitFor();
  await p.locator('#diNote0').fill('Попросил в переписке 20 декабря');
  assert.equal(await button(p, 's-directinvite-new', 'Сохранить и отправить').count(), 0, 'правка отменяет проверку');
  await button(p, 's-directinvite-new', 'Проверить').click();
  await button(p, 's-directinvite-new', 'Сохранить и отправить').click();
  await one.getByText('Операция выполняется', {exact: false}).waitFor();
  assert.deepEqual(posts.slice(-1), [['/run', {ids: [10], mode: 'send'}]]);
  assert.match((await p.evaluate(() => window.__confirms)).at(-1), /@new_reader/);
  // Операция закончилась: карточка узнаёт об этом сама.
  db[10] = {...db[3], id: 10, person: 'new_reader'};
  await one.getByText('В чате, добавили вы').waitFor({timeout: 9000});
  await layout(p, 's-directinvite-one', width);
  await shot(p, 'confirmed', width);
  await p.evaluate(() => back());
  assert.equal(await screen(p, 's-directinvite').count(), 1, '«назад» ведёт в список, а не в пустую форму');
  assert.deepEqual(errors, []);
});

test('поздний ответ прошлой карточки не рисуется поверх новой', async t => {
  const db = fixtures();
  let release;
  const slow = new Promise(res => { release = res; });
  const {p} = await open(t, 390, async (r, method, route) => {
    if (route === '') return r.fulfill({json: {items: Object.values(db), next: null}});
    if (route === '/1') await slow;
    return r.fulfill({json: {ok: true, invite: db[route.slice(1)]}});
  });
  await p.evaluate(() => openDirectInvites());
  await screen(p, 's-directinvite').getByText('reader_one').click();
  await p.evaluate(() => back());
  await screen(p, 's-directinvite').getByText('reader_three').click();
  const one = screen(p, 's-directinvite-one');
  await one.getByText('В чате, добавили вы').waitFor();
  const late = p.waitForResponse(x => x.url().endsWith('/direct_invites/1'));
  release();
  await late;
  await p.evaluate(() => new Promise(r => setTimeout(r, 50)));
  assert.equal(await one.getByText('reader_one').count(), 0);
  assert.equal(await one.getByText('В чате, добавили вы').count(), 1);
});

test('потерянный ответ на отправку: экран сверяется с журналом и не шлёт второй раз', async t => {
  const db = fixtures();
  let runs = 0;
  const {p} = await open(t, 390, (r, method, route) => {
    if (route === '') return r.fulfill({json: {items: Object.values(db), next: null}});
    if (route === '/run') { runs++; db[1] = {...db[1], running: true, actions: ['withdraw']}; return r.abort('connectionreset'); }
    return r.fulfill({json: {ok: true, invite: db[route.slice(1)]}});
  });
  await p.evaluate(() => openDirectInvites());
  await screen(p, 's-directinvite').getByText('reader_one').click();
  const send = button(p, 's-directinvite-one', 'Отправить приглашение');
  await send.waitFor();
  await p.evaluate(() => { diDo('diRun', 'send'); diDo('diRun', 'send'); });
  await screen(p, 's-directinvite-one').getByText('Операция выполняется', {exact: false}).waitFor();
  assert.equal(await send.count(), 0);
  assert.equal(runs, 1);
});

test('сбой чтения: ошибка с повтором, прежние данные помечены', async t => {
  const db = fixtures();
  let down = true;
  const {p} = await open(t, 320, (r, method, route) => {
    if (down) return r.fulfill({status: 500, json: {error: 'сбой базы'}});
    if (route === '') return r.fulfill({json: {items: Object.values(db), next: null}});
    return r.fulfill({json: {ok: true, invite: db[route.slice(1)]}});
  });
  await p.evaluate(() => openDirectInvites());
  const list = screen(p, 's-directinvite');
  await list.getByRole('alert').getByText('Внутренняя ошибка сервиса', {exact: false}).waitFor();
  assert.equal(await list.getByText('Здесь будут приглашения', {exact: false}).count(), 0, 'сбой не выдаётся за пустой список');
  down = false;
  await button(p, 's-directinvite', 'Повторить').click();
  await list.getByText('reader_one').click();
  await screen(p, 's-directinvite-one').getByText('Готово к отправке').waitFor();
  down = true;
  await p.evaluate(() => diDo('diOneLoad'));
  await screen(p, 's-directinvite-one').getByText('Показаны прежние данные').waitFor();
  assert.equal(await screen(p, 's-directinvite-one').getByText('Готово к отправке').count(), 1);
});

test('сервер молчит: через тайм-аут карточка говорит об этом, а не крутит загрузку', async t => {
  const db = fixtures();
  let silent = true;
  const {p} = await open(t, 390, (r, method, route) => {
    if (route === '') return r.fulfill({json: {items: Object.values(db), next: null}});
    if (silent) return undefined;            // запрос висит без ответа
    return r.fulfill({json: {ok: true, invite: db[route.slice(1)]}});
  });
  await p.evaluate(() => openDirectInvites());
  await screen(p, 's-directinvite').getByText('reader_one').waitFor();
  await p.clock.install();
  await screen(p, 's-directinvite').getByText('reader_one').click();
  await p.clock.fastForward(31000);
  await screen(p, 's-directinvite-one').getByRole('alert').getByText('Сервер не отвечает', {exact: false}).waitFor();
  silent = false;
  await button(p, 's-directinvite-one', 'Повторить').click();
  await screen(p, 's-directinvite-one').getByText('Готово к отправке').waitFor();
});

for (const width of [320, 390, 430]) test(`${width}: выбор из базы согласий без ручного ввода`, async t => {
  const db = fixtures(), asked = [];
  let sent = null, down = true;
  const people = Array.from({length: 3}, (_, i) => ({person: '@waiting_reader_number_' + i, source: 'Форма на сайте клуба', at: T - i * 86400, old: i === 2}));
  const {p, errors} = await open(t, width, (r, method, route, body) => {
    const q = new URL(r.request().url()).searchParams;
    if (route === '') return r.fulfill({json: {items: Object.values(db), next: null}});
    if (route === '/channels') return r.fulfill({json: {channels: [{id: 777, title: channel.title, username: 'club', account: 'Анна'}], max_people: 2}});
    if (route === '/waiting') {
      asked.push([q.get('channel_id'), q.get('q'), q.get('after')]);
      if (down) return r.fulfill({status: 503, json: {error: 'сбой'}});
      const found = people.filter(x => x.person.includes(q.get('q')));
      return r.fulfill({json: {items: q.get('after') ? found.slice(2) : found.slice(0, 2), next: found.length > 2 && !q.get('after') ? T + ':x' : null,
        counts: {waiting: 3, invited: 4, refused: 1, phone: 0}}});
    }
    if (route === '/compile') {
      sent = body;
      return r.fulfill({json: {ok: true, items: body.people.map((x, row) => ({row, person: x.person, ready: true, problems: [], id: null, open_id: null,
        consent: {from: 'base', source: 'Форма на сайте клуба'}}))}});
    }
  }, !!SHOTS);
  await p.evaluate(() => openDirectInvites());
  await button(p, 's-directinvite', 'Новое приглашение').click();
  const form = screen(p, 's-directinvite-new');
  await button(p, 's-directinvite-new', 'Выбрать из базы согласий').click();
  await form.getByText('Сначала выберите чат', {exact: false}).waitFor();
  assert.equal(asked.length, 0);
  await p.locator('#diChannel').selectOption('777');
  await form.getByRole('alert').getByText('Не удалось загрузить').waitFor();
  down = false;
  await button(p, 's-directinvite-new', 'Повторить').click();
  await form.getByText('приглашение сюда уже есть: 4, просили не приглашать: 1', {exact: false}).waitFor();
  await button(p, 's-directinvite-new', 'Показать ещё').click();
  const boxes = form.locator('#diBaseList input');
  await boxes.nth(2).waitFor();
  await boxes.nth(0).check();
  await boxes.nth(2).check();
  await boxes.nth(1).click();
  assert.deepEqual(await boxes.evaluateAll(xs => xs.map(x => x.checked)), [true, false, true], 'сверх предела не выбирается');
  assert.equal(await form.locator('#diPeople fieldset').count(), 2, 'пустая строка ввода ушла');
  assert.equal(await form.locator('#diPeople textarea').count(), 0, 'пояснение писать не нужно');
  await layout(p, 's-directinvite-new', width);
  await shot(p, 'base', width);
  await p.locator('#diBaseQ').fill('number_1');
  await form.locator('#diBaseList li').nth(1).waitFor({state: 'detached'});
  assert.equal(await p.evaluate(() => document.activeElement.id), 'diBaseQ', 'поиск не теряет фокус');
  await button(p, 's-directinvite-new', 'Проверить').click();
  await button(p, 's-directinvite-new', 'Сохранить и отправить').waitFor();
  assert.deepEqual(sent.people.map(x => x.person), ['@waiting_reader_number_0', '@waiting_reader_number_2']);
  await button(p, 's-directinvite-new', 'Убрать').first().click();
  assert.equal(await form.locator('#diPeople fieldset').count(), 1);
  assert.deepEqual(errors, []);
});
