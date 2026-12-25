// Проекты сообществ в настоящем Chromium поверх НАСТОЯЩЕГО сервера и Postgres
// (его поднимает tests/test_spaces_browser.py): путь владельца от описания до
// записи в сообщество на ширине 320, 390 и 430. Данные синтетические,
// наружу страница не ходит.
//   BASE=http://127.0.0.1:PORT node deploy/scripts/check_spaces_dom.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const BASE = process.env.BASE, SHOTS = process.env.SHOTS || '';
const GOAL = 'Клуб предпринимателей: знакомства, вакансии, предложения услуг. Без рекламы, до 7 разделов';
const browser = await (await chromiumOf()).launch(LAUNCH);
const out = {};
try {
  for (const [width, colorScheme] of [[320, 'dark'], [390, 'light'], [430, 'dark']]) {
    const ctx = await browser.newContext({viewport: {width, height: 844}, serviceWorkers: 'block', deviceScaleFactor: SHOTS ? 2 : 1});
    const page = await ctx.newPage(), errors = [], bad = [];
    page.setDefaultTimeout(8000);
    // Песочница-iframe чужих предпросмотров спорит с подменами самого Playwright, не с приложением.
    page.on('pageerror', e => { if (!/document is sandboxed|context is sandboxed/.test(e.message)) errors.push(e.message); });
    page.on('response', r => { if (r.url().includes('/spaces') && r.status() >= 500) bad.push(r.url()); });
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
        showConfirm: (m, f) => { window.__asked = m; f(true); },
        HapticFeedback: {impactOccurred: noop, notificationOccurred: noop}, BackButton: {show: noop, hide: noop, onClick: noop}};
      Object.defineProperty(window, 'Telegram', {get: () => ({WebApp: wa}), set: noop});
      localStorage.setItem('infragram_session_token', 'stub');
    }, colorScheme);
    await page.goto(BASE + '/miniapp/');
    assert.equal(await page.locator('#fatal-boot').isVisible(), false, await page.locator('#fatal-boot').textContent());
    await page.addStyleTag({content: '*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.waitForFunction(() => typeof openCommunityBuilder === 'function');

    let taps = 0;
    const scr = page.locator('#s-space'), sh = page.locator('#spcSheet');
    const tap = async l => { taps++; await l.first().click(); };
    const act = (root, a, text) => root.locator(`[data-a="${a}"]` + (text ? `:has-text("${text}")` : ''));
    const shot = async n => { if (SHOTS && width === 390) await page.screenshot({path: `${SHOTS}/${n}.png`}); };
    // Ничего не вылезает за край и ни одна цель не мельче 32 px.
    const fits = async what => {
      const r = await page.evaluate(() => {
        const box = document.getElementById('spcSheet') || document.querySelector('.screen.show'), W = innerWidth;
        const wide = [...box.querySelectorAll('*')].filter(e => { const b = e.getBoundingClientRect();
          return b.width && !e.closest('.spc-chips,.filter-chips,textarea,svg') && (b.right > W + 1 || b.left < -1); }).map(e => e.className + ':' + e.textContent.slice(0, 40));
        const small = [...box.querySelectorAll('button')].filter(e => { const b = e.getBoundingClientRect(); return b.width && (b.height < 32 || b.width < 32); }).map(e => e.textContent.slice(0, 30));
        return {wide, small, doc: document.documentElement.scrollWidth - W};
      });
      assert.deepEqual(r, {wide: [], small: [], doc: 0}, `${width}px, ${what}`);
    };
    // Лист закрывается раньше, чем приходит свежий проект: ждём и ответы, иначе
    // на медленной машине проверка читает экран до сохранения.
    let flying = 0;
    const ours = q => q.url().includes('/api/miniapp/spaces');
    page.on('request', q => { if (ours(q)) flying++; });
    for (const ev of ['requestfinished', 'requestfailed']) page.on(ev, q => { if (ours(q)) flying--; });
    const quiet = async () => { for (let calm = 0, i = 0; calm < 3; i++) { assert.ok(i < 200, 'ответы сервера не пришли'); await page.waitForTimeout(40); calm = flying ? 0 : calm + 1; } };
    const saved = async () => { await sh.waitFor({state: 'detached'}); await quiet(); await scr.locator('#spcPane').waitFor(); };
    const tab = async (k, wait) => { await act(scr, 'tab').and(page.locator(`[data-v="${k}"]`)).click(); if (wait) await scr.locator(wait).first().waitFor(); await fits('вкладка ' + k); };
    const view = async k => { await act(scr, 'view').and(page.locator(`[data-v="${k}"]`)).click(); await fits('вид ' + k); };
    const node = id => page.locator(`#s-space .spc-main[data-a="edit"][data-v="${id}"]`);

    // 1. От описания до проекта.
    await page.evaluate(() => openCommunityBuilder());
    taps++;
    await page.locator('#cbSay').fill(GOAL);
    await shot('0-vhod');
    await tap(page.locator('#s-cb button:has-text("Собрать проект")'));
    await act(sh, 'create').waitFor();
    await fits('черновик проекта'); await shot('1-opisanie');
    assert.equal(await sh.locator('#spcGoal').inputValue(), GOAL, 'описание потерялось по дороге');
    await tap(act(sh, 'create'));
    await scr.locator('#spcPane .spc-row').first().waitFor();
    out[width] = {tapsToProject: taps};
    await fits('проект'); await shot('2-derevo');

    // 2. Шесть представлений показывают одни и те же разделы.
    const names = await page.evaluate(async () => (await api('/api/miniapp/spaces')).projects[0].id)
      .then(id => page.evaluate(i => api('/api/miniapp/spaces/' + i), id))
      .then(d => Object.values(d.space.nodes).filter(n => n.type === 'section').map(n => n.title));
    assert.ok(names.length >= 4);
    for (const k of ['tree', 'graph', 'cards', 'phone', 'text']) {
      await view(k);
      if (k === 'text') await scr.locator('#spcText').waitFor();
      const t = await scr.locator('#spcPane').evaluate(e => e.textContent + [...e.querySelectorAll('textarea')].map(x => x.value).join('') + [...e.querySelectorAll('[aria-label]')].map(x => x.getAttribute('aria-label')).join(' '));
      for (const n of names) assert.ok(t.includes(n), `${width}px: в виде «${k}» нет раздела «${n}»`);
      await shot('3-' + k);
    }
    await view('graph');
    await scr.locator('.spc-g g').first().click();
    assert.ok(await scr.locator('.spc-g path.on').count(), 'связи выбранной роли не подсвечены');
    await fits('связи роли'); await shot('3-graph-rol');
    await view('phone');
    await act(scr, 'topic').first().click();
    await scr.locator('.spc-msg').first().waitFor(); await fits('тема на телефоне');
    await view('set');

    // 3. Вредная правка не сохраняется без явного согласия, полезная — сразу.
    await act(scr, 'edit').and(page.locator('[data-v="guard"]')).click();
    await fits('форма');
    await sh.locator('[data-f="captcha_timeout"]').fill('5');
    await act(sh, 'save').click();
    await act(sh, 'commit').waitFor();
    assert.match(await sh.textContent(), /не успеет нажать/);
    await fits('последствия'); await shot('4-posledstviya');
    await act(sh, 'commit').click(); await saved();
    // Лист закрывается до того, как приехал пересчёт: ждём сам пересчёт, а не вкладку.
    await tab('check'); await page.waitForFunction(() => /^0 из/.test(document.querySelector('#spcPane').textContent.trim())); await shot('5-proverka');
    assert.match(await scr.locator('#spcPane').textContent(), /^0 из \d+ целей/);
    await act(scr, 'fix', 'Дать 3 минуты').click();
    await page.waitForFunction(() => !/^0 из/.test(document.querySelector('#spcPane').textContent.trim()));
    await tab('advice', '.spc-card'); await shot('6-sovety');

    // 4. Черновик, спорная правка, слияние по полям.
    await tab('versions', '.spc-card'); await shot('7-versii');
    await act(scr, 'newBranch').click();
    await act(scr, 'merge').waitFor();
    await view('tree');
    const rename = async (id, v) => { await node(id).click(); await sh.locator('[data-f="title"]').fill(v); await act(sh, 'save').click(); await saved(); await scr.locator(`.row-name:has-text("${v}")`).first().waitFor(); };
    await rename('s:intro', 'Визитки');
    await act(scr, 'branch', 'Основная').click();
    await scr.locator('.row-name:has-text("Знакомства")').first().waitFor();
    await rename('s:intro', 'Кто я');
    await act(scr, 'branch', 'Черновик').click();
    await act(scr, 'merge').click();
    await act(sh, 'pick').first().waitFor();
    assert.equal(await act(sh, 'mergeSave').count(), 0, 'спор можно пропустить');
    await fits('слияние'); await shot('8-sliyanie');
    await act(sh, 'pick', 'Визитки').click();
    await act(sh, 'mergeSave').click(); await saved();
    await scr.locator('.row-name:has-text("Визитки")').first().waitFor();
    assert.equal(await act(scr, 'branch').count(), 0, 'принятый черновик остался висеть');

    // 5. Отменить одно старое решение; удалить раздел и вернуть его.
    await tab('versions', '.spc-card');
    const n0 = await scr.locator('#spcPane .spc-card').count();
    await scr.locator('.spc-card:has-text("Дать 3 минуты") [data-a="undo"]').click();
    await page.waitForFunction(n => document.querySelectorAll('#spcPane .spc-card').length > n, n0);
    // Возврат старой версии сначала показывает, чем за него платят.
    await act(scr, 'restore').last().click();
    await act(sh, 'restoreOk').waitFor(); await fits('возврат версии'); await shot('7b-vozvrat');
    await act(sh, 'close').last().click(); await sh.waitFor({state: 'detached'});
    await tab('build'); await view('tree');
    assert.equal(await scr.locator('.row-name:has-text("Визитки")').count(), 1, 'отмена задела чужую правку');
    await tab('check');
    await act(scr, 'fix', 'Дать 3 минуты').click();
    await page.waitForFunction(() => !/^0 из/.test(document.querySelector('#spcPane').textContent.trim()));

    // 6. Факты держат тексты.
    await tab('facts');
    await act(scr, 'fact', '+ Факт').click();
    await sh.locator('[data-f="key"]').fill('взнос');
    await sh.locator('[data-f="value"]').fill('500 ₽ в месяц');
    await act(sh, 'factSave').click(); await saved();
    await scr.locator('.spc-card:has-text("взнос")').waitFor();
    await tab('build'); await view('tree');
    await node('rules').click();
    await sh.locator('[data-f="text"]').fill('Взнос {{взнос}}. Пишите по теме раздела.');
    await act(sh, 'save').click(); await saved();
    await tab('facts', '.spc-card:has-text("Держатся")'); await shot('9-fakty');

    // 7. Запись в сообщество, правка мимо проекта, возврат её в проект.
    await tab('ship');
    await act(scr, 'apply', 'Опытное ' + width).click();
    await act(scr, 'deploy').waitFor(); await fits('выпуск'); await shot('10-vypusk');
    assert.match(await page.evaluate(() => window.__asked), /только после развёртывания/);
    assert.match(await scr.locator('#spcPane').textContent(), /Подтверждено в Telegram: 0/);
    await page.evaluate(w => fetch('/__drift?w=' + w), width);
    await tab('build'); await view('tree');
    await rename('s:jobs', 'Работа');
    await tab('ship'); await act(scr, 'pull').click();
    await act(scr, 'apply').waitFor();
    await tab('build'); await view('tree');
    await scr.locator('.row-name:has-text("Правка мимо")').first().waitFor();
    await tab('ship'); await act(scr, 'apply').click();
    await page.waitForFunction(() => !document.querySelector('#spcPane [data-a="apply"]'));
    await act(scr, 'deploy').click();
    await page.locator('#s-cbc.show').waitFor();
    await page.locator('#s-cbc-body button:has-text("Предпросмотр")').first().waitFor();

    // 7б. Через месяц: в одном разделе тишина — проект предлагает правку.
    await page.evaluate(w => fetch('/__live?w=' + w), width);
    await page.evaluate(() => openSpaces('project'));
    await page.evaluate(() => { back(); });
    await scr.locator('#spcPane').waitFor();
    await tab('check', '.spc-card:has-text("ни одного сообщения")'); await shot('12-zhizn');
    await act(scr, 'fix', 'Объединить с общим чатом').first().waitFor();

    // 7в. Новая группа прямо из проекта: одно подтверждение, ход, связь.
    await page.evaluate(t => openSpaces('new', t), 'Клуб садоводов: советы, обмен семенами, встречи');
    await act(sh, 'create').waitFor(); await act(sh, 'create').click();
    await scr.locator('.hdr-title:has-text("садоводов")').waitFor();
    await tab('ship', '#spcAcc'); await shot('13-novaya-gruppa');
    await act(scr, 'birth').click();
    await scr.locator('.spc-card:has-text("Группа создаётся")').waitFor(); await fits('создание группы'); await shot('14-sozdaetsya');
    assert.match(await page.evaluate(() => window.__asked), /нельзя отменить/);
    await page.evaluate(() => fetch('/__born'));
    await scr.locator('[data-a="deploy"]').waitFor({timeout: 15000}); await fits('группа создана'); await shot('15-sozdana');

    // 8. Рабочее место: страница из модулей открывает настоящий модуль.
    await page.evaluate(() => openSpaces());
    await act(page.locator('#s-spaces'), 'new', 'рабочее место').click();
    await sh.locator('#spcGoal').fill('Утро: клиенты, Каналы, единорог\nВечером: статистика');
    await act(sh, 'compile').click();
    await act(sh, 'create').waitFor();
    assert.match(await sh.textContent(), /«единорог»/);
    await act(sh, 'create').click();
    await scr.locator('#spcPane .spc-row').first().waitFor();
    await act(scr, 'addTile').first().click(); await fits('выбор модуля');
    await act(sh, 'tilePick', 'Боты').first().click(); await saved();
    await view('open'); await shot('11-rabochee-mesto');
    await act(scr, 'run', 'Боты').click();
    await page.waitForFunction(() => !document.getElementById('s-space').classList.contains('show'));

    assert.deepEqual(errors, [], `${width}px: ошибки страницы`);
    assert.deepEqual(bad, [], `${width}px: сбой сервера`);
    await ctx.close();
  }
  console.log(JSON.stringify(out));
} finally { await browser.close(); }
