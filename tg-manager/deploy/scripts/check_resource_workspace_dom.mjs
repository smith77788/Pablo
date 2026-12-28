// Exercise compact cards against the production lazy build, without real network.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infragram-resource-home-'));
let browser;
const riskFailures=[];
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320, 'dark'], [390, 'light']]) {
    const page = await browser.newPage({ viewport: { width, height: 820 }, serviceWorkers: 'block' });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.setDefaultTimeout(8000);
    let releaseOld, oldStarted;
    const oldGate = new Promise(resolve => { releaseOld = resolve; });
    const oldRequested = new Promise(resolve => { oldStarted = resolve; });
    let releasePageFail, pageFailStarted;
    const pageFailGate = new Promise(resolve => { releasePageFail = resolve; });
    const pageFailRequest = new Promise(resolve => { pageFailStarted = resolve; });
    const historyRequests = [];
    const revertRequests = [];
    let firstFailures = 0, pageFailures = 0, releaseStaleHistory, staleHistoryStarted;
    const staleHistoryGate = new Promise(resolve => { releaseStaleHistory = resolve; });
    const staleHistoryRequested = new Promise(resolve => { staleHistoryStarted = resolve; });
    let releaseHidden, hiddenStarted;
    const hiddenGate = new Promise(resolve => { releaseHidden = resolve; });
    const hiddenRequested = new Promise(resolve => { hiddenStarted = resolve; });
    const row = (id, old_title, new_title) => ({id, old_title, new_title,
      source:'manual', created_at:'2026-11-29T10:00:00Z'});
    const bot = { bot_id: 21, username: 'demo_fixture', first_name: 'Демо', is_active: true };
    const op = { id: 54, label: 'Проверка', status: 'done', total_items: 1, done_items: 1 };
    const account = { id: 32, first_name: 'Новый профиль', is_active: true, acc_status: 'active', trust_score: 71 };
    // «Держать в сети» — такой же дочерний запрос карточки, как риск бана:
    // только после подтверждённого аккаунта.
    const accountEntries=[], accountRisk=[], accountKeep=[];
    const unsafeAccount = '/api/miniapp/account/33';
    let accountTry = 0, riskTry = 0, heldRisk = null, authCalls = 0;
    const accountMutations=[];
    await page.route('**/*', async route => {
      const url = new URL(route.request().url()), p = url.pathname;
      if (url.hostname !== 'compact.test') return route.abort();
      if (p.endsWith('/telegram-web-app.js')) return route.fulfill({ contentType: 'application/javascript', body: '' });
      if (p === '/api/miniapp/auth') { authCalls++; return route.fulfill({json:{token:'stub',user_id:1}}); }
      if (p === '/api/miniapp/bots') return route.fulfill({ json: { bots: [bot], total: 1 } });
      if (p === '/api/miniapp/bot/21') return route.fulfill({ json: {
        bot, total_subscribers: 3, active_subscribers: 2, active_funnels: 0, auto_replies: 0,
      } });
      if (p === '/api/miniapp/channel/-10042') return route.fulfill({ json: {
        channel: { channel_id: -10042, title: 'Редакционный чат', username: 'fixture_chat', type: 'supergroup', role: 'member' },
        recent_ops: [op],
      } });
      if (p === '/api/miniapp/channel/-10044') return route.fulfill({ json: {
        channel: { channel_id: -10044, title: 'Временный чат', type: 'supergroup', role: 'member' },
      } });
      if (p === '/api/miniapp/channel/-10043') return route.fulfill({ json: {
        channel: { channel_id: -10043, title: 'Другой чат', type: 'supergroup', role: 'member' },
      } });
      if (p.endsWith('/identity_revert')) {
        revertRequests.push([p, route.request().postDataJSON()]);
        return route.fulfill({json:{ok:true}});
      }
      if (p.endsWith('/identity_history')) {
        const offset = Number(url.searchParams.get('offset'));
        historyRequests.push([p, offset]);
        if (p.includes('-10044')) {
          hiddenStarted();
          await hiddenGate;
          return route.fulfill({json:{items:[row(16,'Временно скрытое имя','Временный чат')],total:1}});
        }
        if (p.includes('-10043')) return route.fulfill({ json: {items:[], total:0} });
        if (offset === 0) {
          if (firstFailures++ === 0) return route.fulfill({status:500, json:{detail:'Недоступно'}});
          if (firstFailures > 2) {
            staleHistoryStarted();
            await staleHistoryGate;
            return route.fulfill({json:{items:[row(15,'Запоздалое название','Игнорировать')],total:1}});
          }
          return route.fulfill({json:{items:[row(11,'Старое имя','Редакционный чат')],total:3}});
        }
        if (pageFailures++ === 0) {
          pageFailStarted();
          await pageFailGate;
          return route.fulfill({status:500, json:{detail:'Недоступно'}});
        }
        return route.fulfill({json:{items:[row(11,'Старое имя','Редакционный чат'),
          {...row(12,'Первое имя','Старое имя'), reverted_at:'2026-11-30T10:00:00Z'}],total:3}});
      }
      if (p === '/api/miniapp/account/31') {
        oldStarted();
        await oldGate;
        return route.fulfill({ json: { account: { ...account, id: 31, first_name: 'Старый профиль' } } });
      }
      if (p === '/api/miniapp/account/32') return route.fulfill({ json: {
        account, capabilities: { can_invite: false }, recent_ops: [op], security: { foreign_sessions: 1, has_2fa: true },
      } });
      if (p.startsWith('/api/miniapp/account/')) {
        if (route.request().method()!=='GET') accountMutations.push(p);
        else if (p.endsWith('/ban_risk')) accountRisk.push(p);
        else if (p.endsWith('/keep_online')) accountKeep.push(p);
        else accountEntries.push(url.pathname+url.search);
      }
      if (p === '/api/miniapp/account/34') return route.fulfill({json:{
        account:{...account,id:34,first_name:'Проверка формата риска'},
      }});
      if (p === '/api/miniapp/account/35') return route.fulfill({json:{
        account:{...account,id:35,first_name:'Профиль для возврата'},
      }});
      if (p === '/api/miniapp/account/35/sessions') {
        return route.fulfill({json:{ok:true,sessions:[],can_close:true}});
      }
      if (p.endsWith('/ban_risk')) {
        const id=Number(p.split('/').at(-2));
        const known={account_id:id,risk_level:'low',risk_label:'🟢 Низкий',risk_score:8,reasons:[],failed:false};
        if (id===35) {
          const hold = heldRisk;
          if (hold) {
            heldRisk = null;
            hold.started();
            await hold.until;
            if (hold.status !== 200) return route.fulfill({status:hold.status,json:{error:'Проверка недоступна'}});
          }
          return route.fulfill({json:{...known, risk_score:11}});
        }
        if(id!==34)return route.fulfill({json:known});
        const candidate=[{...known,account_id:35,reasons:['Чужая причина']},null,
          {...known,reasons:'Некорректные причины'},{...known,risk_score:0}][riskTry++];
        return route.fulfill({json:candidate});
      }
      if (p === unsafeAccount) {
        const attempt=accountTry++;
        if (attempt===0) return route.fulfill({json:{account:{...account,id:34,first_name:'Не тот аккаунт'}}});
        if (attempt===1) return route.fulfill({json:{account:{first_name:'Неизвестный аккаунт'}}});
        if (attempt===2) return route.fulfill({status:403,json:{error:'Доступ закрыт'}});
        return route.fulfill({json:{account:{...account,id:33,first_name:'Верный аккаунт'}}});
      }

      if (p.startsWith('/api/')) return route.fulfill({ json: { ok: true, items: [], total: 0, risk_score: 8, recent_activity: [] } });
      const name = p.replace(/^\/miniapp\//, '') || 'index.html';
      const file = path.resolve(output, name);
      if (!file.startsWith(output + path.sep) || !fs.existsSync(file)) return route.fulfill({ status: 404 });
      const types = { '.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css' };
      return route.fulfill({ path: file, contentType: types[path.extname(file)] });
    });
    await page.addInitScript(colorScheme => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = { initData: 'stub', initDataUnsafe: { user: { id: 1, first_name: 'Test' } },
        colorScheme, themeParams: {}, platform: 'android', version: '8.0', ready: noop, expand: noop,
        onEvent: noop, offEvent: noop, setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        HapticFeedback: { impactOccurred: noop, notificationOccurred: noop },
        showConfirm: (_, done) => { window.historyConfirm = done; },
        BackButton: { show: noop, hide: noop, onClick: noop } };
      window.fixtureAccountWa=wa;
      Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: wa }), set: noop });
      localStorage.setItem('infragram_session_token', 'stub');
    }, theme);
    await page.goto('http://compact.test/miniapp/');
    await page.addStyleTag({ content:'*,*::before,*::after{animation:none!important;transition:none!important}' });

    const home = page.locator('#s-home');
    assert.equal(await home.locator('.qa-grid').first().getByRole('button').count(), 4);
    assert.equal(await page.locator('#kpiScroll').isVisible(), false);
    await page.getByText('Ресурсы и журнал событий', { exact: true }).click();
    assert.equal(await page.locator('#kpiScroll').isVisible(), true);
    await home.locator('.qa-grid').first().getByRole('button', { name: 'Боты' }).click();
    await page.locator('#s-bots.show').waitFor();
    await page.evaluate(() => openBot(21));
    const botCard = page.locator('#bd-body');
    await botCard.getByRole('button', { name: 'Входящие' }).waitFor();
    const delBot = botCard.getByRole('button', { name: 'Удалить бота', includeHidden: true });
    assert.equal(await delBot.isVisible(), false);
    await botCard.locator('summary').filter({ hasText: 'Управление ботом' }).focus();
    await page.keyboard.press('Enter');
    assert.equal(await delBot.isVisible(), true);

    await page.evaluate(() => openChannel(-10042));
    const channel = page.locator('#chd-body');
    await channel.getByText('Редакционный чат', { exact: true }).waitFor();
    assert.equal(await channel.getByRole('button', { name: 'Настройки' }).count(), 0);
    assert.equal(await channel.locator('#chdAutoposts').count(), 1);
    await channel.getByText('Очистка и удаление', { exact: true }).click();
    await channel.getByRole('button', { name: 'Покинуть' }).waitFor();
    assert.equal(await channel.getByRole('button', { name: 'Удалить в Telegram', includeHidden: true }).count(), 0);
    await channel.getByText('Журнал ресурса', { exact: true }).click();
    await channel.getByRole('button', { name: 'Открыть операцию' }).waitFor();
    assert.equal(await channel.getByRole('button', { name: 'Открыть операцию' }).getAttribute('onclick'), 'openOpDetail(54)');

    assert.equal(historyRequests.length, 0);
    await channel.getByText('История названий', { exact: true }).click();
    const history = channel.locator('#chdNames');
    await history.getByRole('button', {name:'Повторить'}).click();
    await history.getByText('Старое имя → Редакционный чат', {exact:true}).waitFor();
    const moreHistory = history.getByRole('button', {name:'Показать ещё'});
    assert.ok(await moreHistory.evaluate(e => e===document.activeElement), 'retry returns focus to next-page control');
    await moreHistory.click();
    await pageFailRequest;
    const status = history.getByRole('status');
    assert.ok(await status.evaluate(e => e===document.activeElement), 'pending history transfer moves focus to status');
    const summary = channel.locator('summary').filter({hasText:'История названий'});
    await summary.focus();
    releasePageFail();
    await history.getByRole('button', {name:'Повторить'}).waitFor();
    assert.ok(await summary.evaluate(e => e===document.activeElement), 'do not steal focus after user moves away');
    assert.equal(await history.getByText('Старое имя → Редакционный чат', {exact:true}).count(), 1);
    await history.getByRole('button', {name:'Повторить'}).click();
    await history.getByText('Первое имя → Старое имя', {exact:true}).waitFor();
    assert.equal(await history.getByText('Старое имя → Редакционный чат', {exact:true}).count(), 1);
    assert.equal(await history.getByRole('button', {name:'Показать ещё'}).count(), 0);
    assert.ok(await status.evaluate(e => e===document.activeElement), 'final response keeps focus on history status');
    assert.match(await status.textContent(), /Записей загружено: 2/);
    assert.equal(await history.getByRole('button', {name:'Вернуть'}).count(), 1);
    assert.deepEqual(historyRequests.map(x => x[1]), [0,0,1,1]);

    await history.getByRole('button', {name:'Вернуть'}).click();
    await page.waitForFunction(() => !!window.historyConfirm);
    const posted = page.waitForResponse(response => response.url().endsWith('/identity_revert'));
    await page.evaluate(() => { window.historyConfirm(true); window.historyConfirm = null; });
    await posted;
    assert.deepEqual(revertRequests, [['/api/miniapp/channel/-10042/identity_revert',{history_id:11}]]);

    // Смена ресурса, пока диалог подтверждения ждёт ответа, не меняет цель.
    await history.getByRole('button', {name:'Вернуть'}).click();
    await page.waitForFunction(() => !!window.historyConfirm);
    await page.evaluate(() => openChannel(-10043));
    await page.evaluate(() => { window.historyConfirm(true); window.historyConfirm = null; });
    await channel.getByText('История названий', { exact: true }).click();
    await channel.getByText('Переименований пока нет.', {exact:true}).waitFor();
    assert.equal(revertRequests.length, 1);

    // Старый HTTP-ответ не должен перерисовать новый ресурс.
    await page.evaluate(() => openChannel(-10042));
    await channel.getByText('История названий', { exact: true }).click();
    await staleHistoryRequested;
    await page.evaluate(() => openChannel(-10043));
    await channel.getByText('История названий', { exact: true }).click();
    await channel.getByText('Переименований пока нет.', {exact:true}).waitFor();
    const staleHistoryFinished = page.waitForResponse(response =>
      response.url().includes('/channel/-10042/identity_history'), {timeout:3000});
    releaseStaleHistory();
    await staleHistoryFinished;
    assert.equal(await channel.getByText('Запоздалое название → Игнорировать', {exact:true}).count(), 0);

    // Уход в соседний экран не теряет результат для прежней карточки.
    await page.evaluate(() => openChannel(-10044));
    await channel.getByText('История названий', {exact:true}).click();
    await hiddenRequested;
    await page.evaluate(() => openBot(21));
    const hiddenFinished = page.waitForResponse(response =>
      response.url().includes('/channel/-10044/identity_history'), {timeout:3000});
    releaseHidden();
    await hiddenFinished;
    await page.evaluate(() => back());
    await channel.getByText('Временно скрытое имя → Временный чат', {exact:true}).waitFor();

    await page.evaluate(() => { window.oldFixtureRequest = openAccount(31); });
    await oldRequested;
    await page.evaluate(() => openAccount(32));
    releaseOld();
    await page.evaluate(() => window.oldFixtureRequest);
    const card = page.locator('#acd-body');
    await card.getByText('Новый профиль', { exact: true }).waitFor();
    assert.equal(await card.getByText('Старый профиль', { exact: true }).count(), 0);
    await card.getByText('Чужих сеансов: 1', { exact: true }).waitFor();
    assert.equal(await card.getByRole('button', { name: 'Удалить аккаунт', includeHidden: true }).isVisible(), false);
    await card.getByText('Данные и возможности', { exact: true }).click();
    assert.equal(await card.getByText('Не проверено', { exact: true }).count(), 5);
    assert.equal(await card.getByText('✗ Нет', { exact: true }).count(), 1);
    assert.ok(await card.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    const accMenu=page.locator('#acd-resource-menu');
    const rejected='Ответ не совпал с выбранным аккаунтом.';
    await page.evaluate(()=>openAccount('33'));
    assert.equal(await card.getByText('Не тот аккаунт',{exact:true}).count(),0);
    await card.getByText(rejected,{exact:true}).waitFor({timeout:2000});
    assert.ok(await accMenu.isHidden());
    assert.equal(await page.evaluate(()=>window._accDetail),null);
    assert.deepEqual(accountRisk.filter(p=>p.startsWith(unsafeAccount+'/')),[]);
    assert.deepEqual(accountKeep.filter(p=>p.startsWith(unsafeAccount+'/')),[]);

    await card.getByRole('button',{name:/Повторить/}).click();
    await card.getByText(rejected,{exact:true}).waitFor();
    assert.ok(await accMenu.isHidden());
    assert.equal(await card.getByText('Неизвестный аккаунт',{exact:true}).count(),0);
    await card.getByRole('button',{name:/Повторить/}).click();
    await card.getByText('Доступ закрыт',{exact:true}).waitFor();
    assert.ok(await accMenu.isHidden());
    assert.deepEqual(accountRisk.filter(p=>p.startsWith(unsafeAccount+'/')),[]);

    await card.getByRole('button',{name:/Повторить/}).click();
    await card.getByText('Верный аккаунт',{exact:true}).waitFor();
    await card.getByText(/Риск бана за сутки/).waitFor();
    assert.ok(await accMenu.isVisible());
    assert.equal(await page.evaluate(()=>window._accDetail.id),33);
    assert.deepEqual(accountEntries.filter(p=>p.startsWith(unsafeAccount)),
      [unsafeAccount,unsafeAccount,unsafeAccount,unsafeAccount]);
    assert.deepEqual(accountRisk.filter(p=>p.startsWith(unsafeAccount+'/')),[unsafeAccount+'/ban_risk']);
    assert.deepEqual(accountKeep.filter(p=>p.startsWith(unsafeAccount+'/')),[unsafeAccount+'/keep_online']);
    await page.evaluate(()=>openAccount('33?fixture=1'));
    assert.ok(await card.getByText(/Не удалось определить аккаунт/).isVisible());
    assert.ok(await accMenu.isHidden());
    assert.deepEqual(accountEntries.filter(p=>p.startsWith(unsafeAccount)),
      [unsafeAccount,unsafeAccount,unsafeAccount,unsafeAccount]);
    for (let attempt=0; attempt<3; attempt++) {
      await page.evaluate(()=>openAccount('34'));
      await card.getByText(/Риск бана посчитать не вышло/).waitFor();
      assert.equal(await card.getByText(/Чужая причина|Некорректные причины|Считаю риск бана/).count(),0);
    }
    await page.evaluate(()=>openAccount('34'));
    await card.getByText('Проверка формата риска',{exact:true}).waitFor();
    await card.getByText(/0\/100/).waitFor();
    await card.getByText(/🟢 Низкий/).waitFor();
    assert.equal(riskTry,4,'one response is evaluated per proved account opening');
    const coveredRisk = page.locator('#acdBanRisk');
    const risk35 = '/api/miniapp/account/35/ban_risk';
    const settle = () => page.evaluate(() => new Promise(resolve =>
      requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(resolve)))));
    for (const scenario of ['ok','failed','reauth','replace-card','retire-proof','pop']) {
      let mark, finish;
      const started = new Promise(resolve=>{mark=resolve;});
      const status = scenario === 'ok' ? 200 : scenario === 'failed' ? 500 : 401;
      heldRisk = {started:mark, until:new Promise(resolve=>{finish=resolve;}), status};
      const before = accountRisk.filter(p=>p===risk35).length;
      const authBefore = authCalls;
      await page.evaluate(()=>openAccount(35));
      await started;
      await page.evaluate(()=>openAccSessions(35));
      await page.locator('#s-accsessions.show').getByText('Чужих сеансов нет',{exact:true}).waitFor();
      if (scenario==='replace-card') {
        await page.evaluate(()=>openAccount(32));
        await coveredRisk.getByText(/8\/100/).waitFor();
      } else if (scenario==='retire-proof') {
        await page.evaluate(()=>{window.fixtureAccountWa.initData='replacement-proof';});
      } else if (scenario==='pop') {
        await page.evaluate(()=>{back();back();});
      }
      const response = page.waitForResponse(r=>r.url().endsWith(risk35));
      finish();
      await (await response).finished();
      await settle();
      if (scenario==='ok'||scenario==='failed'||scenario==='reauth') {
        if (scenario==='reauth' && authCalls>authBefore) {
          await coveredRisk.getByText(/11\/100/).waitFor({state:'attached'});
        }
        await page.evaluate(()=>back());
        if (scenario==='failed') {
          if (!await coveredRisk.getByText('Внутренняя ошибка сервиса — попробуйте позже',{exact:true}).count())
            riskFailures.push(width+' lost unavailable result while covered');
        } else if (!await coveredRisk.getByText(/11\/100/).count()) {
          riskFailures.push(width+' lost result while covered: '+scenario);
        }
        if (await coveredRisk.getByText(/Считаю риск бана/).count())
          riskFailures.push(width+' stale spinner on Back: '+scenario);
      } else if (scenario==='replace-card') {
        assert.equal(await coveredRisk.getByText(/11\/100|Проверка недоступна/).count(),0);
      } else if (scenario==='retire-proof') {
        await page.evaluate(()=>{window.fixtureAccountWa.initData='stub';back();});
        assert.equal(await coveredRisk.getByText(/11\/100|Проверка недоступна/).count(),0);
      }
      const expected = scenario==='reauth' ? 2 : 1;
      if (accountRisk.filter(p=>p===risk35).length !== before+expected || authCalls !== authBefore+expected-1)
        riskFailures.push(width+' read/re-auth count: '+scenario);
    }
    assert.deepEqual(accountMutations,[]);

    assert.deepEqual(errors, []);
    console.log('OK:', width, theme);
    await page.close();
  }
  assert.deepEqual(riskFailures, []);
} finally {
  if (browser) await browser.close();
  fs.rmSync(output, { recursive: true, force: true });
}
