// «✍️ Написать» на карточке доски: ссылка ведёт в чат, и только когда ник есть.
// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-board-write-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320, 'dark'], [390, 'light']]) {
    const page = await browser.newPage({viewport: {width, height: 844}, serviceWorkers: 'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    const WITH = '00000000-0000-0000-0000-000000000001';
    const WITHOUT = '00000000-0000-0000-0000-000000000002';
    const model = {total: 2, deals_total: 2, columns: [
      {stage: 'lead', label: 'Новый', count: 2, deal_count: 2,
       by_currency: {RUB: 30},
       cards: [{contact_id: WITH, name: 'Иван Петров', stage: 'lead', username: 'ivan_petrov',
                deal_value: 10, currency: 'RUB'},
               {contact_id: WITHOUT, name: 'Без ника', stage: 'lead', username: '',
                deal_value: 20, currency: 'RUB'}],
       deals: [{deal_id: 7, stage: 'lead', title: 'Поставка труб', value: 5, currency: 'RUB',
                contact: 'Иван @ivan_petrov', nick: 'ivan_petrov'},
               {deal_id: 8, stage: 'lead', title: 'Ремонт кровли', value: 6, currency: 'RUB',
                contact: 'Сергей Соколов', nick: ''}]},
      {stage: 'contact', label: 'Связались', count: 0, cards: []},
    ]};
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.hostname !== 'board.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType: 'application/javascript', body: ''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname === '/api/miniapp/auth') return route.fulfill({json: {token: 'stub-a', user_id: 1}});
        if (url.pathname === '/api/miniapp/crm/board') return route.fulfill({json: model});
        return route.fulfill({json: {ok: true}});
      }
      const name = url.pathname.replace(/^\/miniapp\//, '') || 'index.html';
      const file = path.resolve(output, name);
      if (!file.startsWith(output + path.sep) || !fs.existsSync(file)) return route.fulfill({status: 404});
      const types = {'.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css'};
      return route.fulfill({path: file, contentType: types[path.extname(file)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      window.__opened = [];
      const noop = () => {};
      const wa = {initData: 'stub', initDataUnsafe: {user: {id: 1, first_name: 'Test'}}, colorScheme: color,
        themeParams: {}, platform: 'android', version: '8.0', ready: noop, expand: noop, onEvent: noop, offEvent: noop,
        setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        openTelegramLink: url => window.__opened.push(url),
        HapticFeedback: {impactOccurred: noop, notificationOccurred: noop},
        BackButton: {show: noop, hide: noop, onClick: noop}};
      Object.defineProperty(window, 'Telegram', {get: () => ({WebApp: wa}), set: noop});
      localStorage.setItem('infragram_session_token', 'stub');
    }, theme);

    await page.goto('http://board.test/miniapp/');
    await page.evaluate(() => { openDeals(); });
    const card = id => page.locator('#dk-' + id);
    const deal = id => page.locator('#dkd-' + id);
    await card(WITH).waitFor();

    // Кнопка есть ровно там, где по нику откроется чат.
    assert.equal(await card(WITH).locator('.dk-write').count(), 1);
    assert.equal(await card(WITHOUT).locator('.dk-write').count(), 0, 'без ника кнопки нет');
    assert.equal(await deal(7).locator('.dk-write').count(), 1, 'ник из строки клиента');
    assert.equal(await deal(8).locator('.dk-write').count(), 0);

    // Кнопка не перекрыта прозрачной «открывашкой» карточки и не перекрывает имя.
    const write = card(WITH).locator('.dk-write');
    const box = await write.boundingBox();
    const nameEl = card(WITH).locator('.dk-name');
    const name = await nameEl.boundingBox();
    const pad = await nameEl.evaluate(el => parseFloat(getComputedStyle(el).paddingRight));
    assert.ok(box.width >= 44 && box.height >= 44, 'палец попадает: ' + JSON.stringify(box));
    // Текст имени кончается ЛЕВЕЕ кнопок: под две кнопки отступ свой.
    assert.ok(name.x + name.width - pad <= box.x + 1,
              'имя заезжает под кнопки: отступ ' + pad + ' при кнопках с ' + box.x);
    assert.ok(pad >= 88, 'под две кнопки отступ не поднялся: ' + pad);

    await write.click();
    assert.deepEqual(await page.evaluate(() => window.__opened), ['https://t.me/ivan_petrov']);
    // Карточка при этом НЕ открылась: нажали «Написать», а не карточку.
    assert.equal(await page.locator('#mo-dk-card').isVisible(), false);

    // И клавиатурой тоже: кнопка в фокусируемом ряду, а не поверх него.
    await deal(7).locator('.dk-write').focus();
    await page.keyboard.press('Enter');
    assert.deepEqual(await page.evaluate(() => window.__opened),
                     ['https://t.me/ivan_petrov', 'https://t.me/ivan_petrov']);

    assert.deepEqual(errors, []);
    console.log(`clean ${width} ${theme}: «Написать» ведёт в t.me только по настоящему нику`);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output, {recursive: true, force: true});
}
