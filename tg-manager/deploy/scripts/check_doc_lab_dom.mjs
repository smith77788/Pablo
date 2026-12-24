// Парсер материалов в настоящем Chromium поверх НАСТОЯЩЕГО сервера и Postgres
// (его поднимает tests/test_doc_lab_browser.py): путь владельца от описания до
// исходного фрагмента, вопросы, расхождения, правка цепочки, лаборатория и
// отзыв разрешения на ширине 320, 390 и 430. Данные синтетические, наружу
// страница не ходит.
//   BASE=http://127.0.0.1:PORT node deploy/scripts/check_doc_lab_dom.mjs
import assert from 'node:assert/strict';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const BASE = process.env.BASE, SHOTS = process.env.SHOTS || '';
const GOAL = 'артикул, название, цена, количество, сумма и дата поставки';
const items = [['А-1', 'Стол дубовый раздвижной', 12500, 2, 3], ['А-2', 'Стул белый', 3200, 4, 5], ['А-3', 'Лампа настольная', 1990, 7, 6], ['А-4', 'Шкаф', 45000, 3, 7],
  ['А-5', 'Полка угловая', 1250, 10, 8], ['А-6', 'Тумба', 7100, 2, 9], ['А-7', 'Кресло', 9900, 3, 10], ['А-8', 'Диван', 55300, 5, 11]];
const csv = (rows, head = 'Артикул;Наименование;Цена, руб;Кол-во;Сумма, руб;Поставка') =>
  head + '\n' + rows.map(([a, n, p, q, m]) => `${a};${n};${p};${q};${p * q};0${m % 9 + 1}/0${(m + 3) % 9 + 1}/2026`).join('\n') + '\n';
const browser = await (await chromiumOf()).launch(LAUNCH);
const out = {};
try {
  await Promise.all([[320, 'dark'], [390, 'light'], [430, 'dark']].map(async ([width, colorScheme]) => {
    const ctx = await browser.newContext({viewport: {width, height: 844}, serviceWorkers: 'block', deviceScaleFactor: SHOTS ? 2 : 1});
    const page = await ctx.newPage(), errors = [], bad = [];
    page.setDefaultTimeout(20000);
    page.on('pageerror', e => { if (!/document is sandboxed|context is sandboxed/.test(e.message)) errors.push(e.message); });
    page.on('response', r => { if (r.url().includes('/doclab') && r.status() >= 400) bad.push(r.status() + ' ' + r.url()); });
    await page.route('**/*', r => {
      const u = new URL(r.request().url());
      if (u.origin !== BASE) return r.abort();
      if (u.pathname.endsWith('/telegram-web-app.js')) return r.fulfill({contentType: 'application/javascript', body: ''});
      return r.continue();
    });
    await page.addInitScript(cs => {
      if (window.top !== window.self) return;
      const noop = () => {};
      const wa = {initData: 'stub', initDataUnsafe: {user: {id: 1, first_name: 'Test'}}, colorScheme: cs, themeParams: {}, platform: 'android',
        version: '8.0', ready: noop, expand: noop, onEvent: noop, offEvent: noop, setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        showConfirm: (m, f) => { window.__asked = m; f(true); }, openLink: u => { window.__opened = u; },
        HapticFeedback: {impactOccurred: noop, notificationOccurred: noop}, BackButton: {show: noop, hide: noop, onClick: noop}};
      Object.defineProperty(window, 'Telegram', {get: () => ({WebApp: wa}), set: noop});
      localStorage.setItem('infragram_session_token', 'stub');
    }, colorScheme);
    await page.goto(BASE + '/miniapp/');
    await page.addStyleTag({content: '*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.waitForFunction(() => typeof openParser === 'function');

    const scr = page.locator('#s-doclabp'), sh = page.locator('#dlSheet');
    const act = (root, a, text) => root.locator(`[data-a="${a}"]` + (text ? `:has-text("${text}")` : ''));
    const shot = async n => { if (SHOTS && width === 390) await page.screenshot({path: `${SHOTS}/${n}.png`}); };
    // Ничего не вылезает за край и ни одна цель не мельче 32 px.
    const fits = async what => {
      const r = await page.evaluate(() => {
        const box = document.getElementById('dlSheet') || document.querySelector('.screen.show'), W = innerWidth;
        const wide = [...box.querySelectorAll('*')].filter(e => { const b = e.getBoundingClientRect();
          return b.width && !e.closest('.dl-chips,.dl-frag') && (b.right > W + 1 || b.left < -1); }).map(e => e.className + ':' + e.textContent.slice(0, 40));
        const small = [...box.querySelectorAll('button')].filter(e => { const b = e.getBoundingClientRect(); return b.width && (b.height < 32 || b.width < 32); }).map(e => e.textContent.slice(0, 30));
        return {wide, small, doc: document.documentElement.scrollWidth - W};
      });
      assert.deepEqual(r, {wide: [], small: [], doc: 0}, `${width}px, ${what}`);
    };
    let flying = 0;
    const ours = q => q.url().includes('/api/miniapp/doclab');
    page.on('request', q => { if (ours(q)) flying++; });
    for (const ev of ['requestfinished', 'requestfailed']) page.on(ev, q => { if (ours(q)) flying--; });
    const quiet = async () => { for (let calm = 0, i = 0; calm < 3; i++) { assert.ok(i < 300, 'ответы сервера не пришли'); await page.waitForTimeout(40); calm = flying ? 0 : calm + 1; } };
    const tab = async k => { await act(scr, 'tab').and(page.locator(`[data-v="${k}"]`)).click(); await quiet(); await fits('вкладка ' + k); };

    // 1. Из Парсера — к новому разбору: правила видны до запуска.
    await page.evaluate(() => openParser());
    await page.locator('#parserDocs').click();
    await quiet(); await fits('список');
    await act(page.locator('#s-doclab'), 'new').click();
    await sh.locator('#dlGoal').fill(GOAL);
    await sh.locator('#dlFile').setInputFiles({name: 'прайс.csv', mimeType: 'text/csv', buffer: Buffer.from(csv(items))});
    await fits('новый разбор'); await shot('1-novyy');
    await act(sh, 'create').click();
    await act(scr, 'start').waitFor(); await quiet(); await fits('черновик правил'); await shot('2-pravila');
    assert.match(await scr.textContent(), /колонка «Цена, руб»/);
    await act(scr, 'start').click();
    await scr.locator('#dlRecs .dl-card').first().waitFor(); await quiet();
    assert.equal(await scr.locator('#dlRecs .dl-card').count(), items.length);

    // 2. Двусмысленная дата — вопрос, один ответ решает всю колонку.
    await tab('ask'); await shot('3-voprosy');
    assert.equal(await act(scr, 'answer', 'сначала день').count(), 1);
    await act(scr, 'answer', 'сначала день').click(); await quiet();
    assert.equal(await act(scr, 'answer').count(), 0, 'вопрос остался после ответа');

    // 3. Второй источник спорит о цене; спорное не выбирается молча.
    const other = items.map(x => x[0] === 'А-1' ? ['А-1', x[1], 13900, x[3], x[4]] : x);
    await tab('files');
    await act(scr, 'file', 'Добавить').click();
    await sh.locator('#dlText').fill(csv(other, 'Код;Товар;Стоимость, руб;Количество;Итоговая сумма, руб;Дата').replace(/\/2026/g, '/26'));
    await sh.locator('#dlOrigin').selectOption('given');
    await fits('добавить материал');
    await act(sh, 'fileSave').click(); await sh.waitFor({state: 'detached'}); await quiet(); await fits('материалы'); await shot('4-materialy');
    await tab('data'); await shot('5-rezultat');
    await act(scr, 'only', 'Требуют решения').click(); await quiet();
    await act(scr, 'rec', 'Разобрать').first().click();
    await sh.waitFor(); await fits('запись'); await shot('6-raskhozhdenie');
    assert.match(await sh.textContent(), /источники говорят разное/);

    // 4. От значения — к фрагменту и независимой проверке.
    await act(sh, 'proof', '12').first().click();
    await sh.locator('.dl-hit').waitFor(); await fits('доказательство'); await shot('7-dokazatelstvo');
    assert.equal((await sh.locator('.dl-hit').textContent()).trim(), '12500');
    assert.match(await sh.textContent(), /Перепроверено отдельной программой/);
    await act(sh, 'close').first().click();

    // 5. Цепочка: блок добавляется, проверка считает нарушения, схема помнит версии.
    await tab('build'); await shot('8-sborka');
    await act(scr, 'norm').click(); await sh.locator('#dlF').selectOption('название'); await sh.locator('#dlHow').selectOption('upper');
    await fits('нормализация'); await act(sh, 'normSave').click(); await sh.waitFor({state: 'detached'}); await quiet();
    await act(scr, 'rules').first().click(); await sh.locator('#dlF').selectOption('цена'); await sh.locator('#dlRule').selectOption('>'); await sh.locator('#dlVal').fill('3 000');
    await fits('правила'); await act(sh, 'ruleAdd').click(); await sh.waitFor({state: 'detached'}); await quiet();
    assert.match(await scr.textContent(), /нарушено в 4/); await fits('цепочка');
    await act(scr, 'field', 'Цена').first().click(); await fits('поле'); await act(sh, 'close').first().click();
    await act(scr, 'history').click(); await sh.waitFor(); await fits('версии');
    assert.ok(await act(sh, 'restore').count() >= 2); await act(sh, 'close').first().click();
    await act(scr, 'save').click();
    await page.waitForFunction(() => /doclab\/\d+\/export\?/.test(window.__opened || ''));

    // 6. Лаборатория и отзыв разрешения.
    await tab('lab'); await act(scr, 'twin').click(); await scr.locator('.dl-bar').first().waitFor(); await quiet(); await fits('лаборатория'); await shot('9-laboratoriya');
    const safe = Number((await scr.textContent()).match(/Без тихих ошибок: ([\d.]+)/)[1]);
    assert.ok(safe >= 95, 'надёжность ' + safe);
    await tab('files'); await act(scr, 'revoke').last().click(); await quiet();
    assert.match(await page.evaluate(() => window.__asked), /без возврата/);
    assert.match(await scr.textContent(), /Разрешение отозвано/); await fits('после отзыва');
    await tab('data'); await act(scr, 'only', 'Требуют решения').click(); await quiet();
    assert.equal(await scr.locator('#dlRecs .dl-card').count(), 0, 'спор исчезает вместе с источником');

    assert.deepEqual(errors, []); assert.deepEqual(bad, []);
    out[width] = {safe};
    await ctx.close();
  }));
  console.log(JSON.stringify(out));
} finally { await browser.close(); }
