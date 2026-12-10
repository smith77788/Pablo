// Production lazy build with intercepted, synthetic requests only.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const out = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-account-editor-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])', process.env.MINIAPP_SOURCE || 'mini_app', out]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, colorScheme] of [[320, 'dark'], [390, 'light']]) {
    const page = await browser.newPage({ viewport: { width, height: 844 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(5000);
    const errors = [], posts = [], reads = [];
    const riskResponse = new Map();
    const riskDelays = new Map();
    page.on('pageerror', error => errors.push(error.message));
    const account = id => ({ id, first_name: 'Account ' + id, account_notes: 'Note ' + id, cluster: 'original', stage: 'ready' });
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), name = url.pathname;
      if (url.hostname !== 'account-editor.test') return route.abort();
      if (name.endsWith('/telegram-web-app.js')) return route.fulfill({ contentType: 'application/javascript', body: '' });
      const riskMatch = name.match(/^\/api\/miniapp\/account\/(11|22)\/ban_risk$/);
      if (riskMatch) {
        const [, id] = riskMatch;
        const delay = riskDelays.get(id);
        if (delay) { delay.start(); await delay.done; }
        const data = riskResponse.get(id);
        return route.fulfill({ contentType:'application/json', body:JSON.stringify(data===undefined?{failed:true}:data) });
      }
      const match = name.match(/^\/api\/miniapp\/account\/(11|22)(?:\/(note|meta))?$/);
      if (match) {
        const [, id, action] = match;
        if (action && req.method() === 'POST') {
          const request = { action, id, body: req.postDataJSON(), method: req.method() };
          const status = await new Promise(resolve => posts.push({ request, resolve }));
          return route.fulfill({ status, json: status === 200 ? { ok: true } : { error: 'Synthetic forbidden' } });
        }
        reads.push(id);
        return route.fulfill({ json: { account: account(+id) } });
      }
      if (name.endsWith('/auth')) {
        const token = req.headers().authorization ? 'fixture-refreshed' : 'fixture-token';
        return route.fulfill({ json: { token, user_id: 1 } });
      }
      if (name.startsWith('/api/')) return route.fulfill({ json: { ok: true } });
      const file = path.resolve(out, name.replace(/^\/miniapp\//, '') || 'index.html');
      if (!file.startsWith(out + path.sep) || !fs.existsSync(file)) return route.fulfill({ status: 404 });
      return route.fulfill({ path: file, contentType: { '.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css' }[path.extname(file)] });
    });
    await page.addInitScript(colorScheme => {
      // Only initialize the intercepted top-level Mini App, not sandboxed previews.
      if (window.top !== window.self || window.origin !== 'http://account-editor.test') return;
      const noop = () => {};
      window.__lzNoIdle = true;
      const wa = { initData: 'fixture-data', initDataUnsafe: { user: { id: 1, first_name: 'Test' } },
        colorScheme, version: '8.0', platform: 'android', themeParams: {},
        ready: noop, expand: noop, onEvent: noop, offEvent: noop,
        setHeaderColor: noop, setBackgroundColor: noop, setBottomBarColor: noop,
        HapticFeedback: { impactOccurred: noop, notificationOccurred: noop },
        BackButton: { show: noop, hide: noop, onClick: noop } };
      Object.defineProperty(window, 'Telegram', { get: () => ({ WebApp: wa }), set: noop });
      localStorage.setItem('infragram_session_token', 'fixture-token');
    }, colorScheme);
    await page.goto('http://account-editor.test/miniapp/');
    await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
    await page.evaluate(() => {
      window.fixtureSaves = [];
      for (const name of ['submitAccNote', 'submitAccMeta']) {
        const submit = window[name];
        window[name] = () => { window.fixtureSaves.push(submit()); };
      }
    });
    const card = async id => {
      await page.evaluate(id => openAccount(id), id);
      await page.waitForFunction(id => window._accDetail?.id === id, id);
    };
    const note = page.locator('#mo-acc-note'), meta = page.locator('#mo-acc-meta');
    const draft = note.locator('#antText'), label = meta.locator('#amLabel');
    const noteBtn = note.locator('#antBtn'), metaBtn = meta.locator('#amBtn');
    const open = async (kind, id) => {
      const summary = page.locator('#acd-body summary').filter({ hasText: 'Настройки аккаунта' });
      if (!(await summary.evaluate(el => el.parentElement.open))) await summary.click();
      await page.locator(`#acd-body button[onclick="openAcc${kind}(${id})"]`).click();
    };
    const close = modal => modal.getByRole('button', { name: 'Закрыть' }).click();
    const sent = async i => {
      for (let n = 0; !posts[i] && n < 200; n++) await new Promise(r => setTimeout(r, 10));
      assert.ok(posts[i], 'expected POST #' + i);
    };
    const deliver = async (i, status) => {
      posts[i].resolve(status);
      await page.evaluate(i => window.fixtureSaves[i], i);
    };

    const risk = page.locator('#acdBanRisk');
    const noScore = 'Риск бана посчитать не вышло — это не «риск низкий».';
    for(const value of [
      null,
      {account_id:22,risk_score:101,failed:false,risk_label:'Старая оценка',reasons:[]},
      {account_id:11,risk_score:44,failed:false,risk_label:'Не тот аккаунт',reasons:[]},
      {account_id:22,risk_score:44,failed:false,risk_label:'Оценка',reasons:'не список'},
    ]){
      riskResponse.set('22',value);
      await card(22);
      await risk.getByText(noScore,{exact:true}).waitFor({timeout:1800});
    }
    const currentRisk={account_id:22,risk_score:27,failed:false,risk_label:'Умеренный',reasons:['Локальная причина']};
    const oldRisk={account_id:11,risk_score:99,failed:false,risk_label:'Устаревший',reasons:[]};
    let startOld,finishOld;
    const started=new Promise(r=>{startOld=r;});
    riskDelays.set('11',{start:startOld,done:new Promise(r=>{finishOld=r;})});
    riskResponse.set('11',oldRisk);riskResponse.set('22',currentRisk);
    await card(11);await started;
    await card(22);
    await risk.getByText('Умеренный · 27/100').waitFor();
    const oldReply=page.waitForResponse(r=>r.url().endsWith('/11/ban_risk'));
    finishOld();await oldReply;await page.evaluate(()=>new Promise(requestAnimationFrame));
    riskDelays.delete('11');
    assert.match(await risk.innerText(),/Умеренный · 27\/100/);
    assert.doesNotMatch(await risk.innerText(),/Устаревший|99\/100/);
    assert.deepEqual(posts,[]);
    assert.deepEqual(errors,[]);
    let write=0;
    if(!process.env.EDITOR_ERRORS_TEST){
      await card(22);
      await page.evaluate(() => {
        push('s-work-center');
        openAccMeta(22, window._accDetail);
      });
      const inCatalogue=[...reads];
      await label.fill('Edited from catalogue'); await metaBtn.click(); await sent(write);
      await deliver(write++, 200);
      assert.equal(await meta.isVisible(), false);
      assert.equal(await page.evaluate(() => STACK.at(-1)), 's-work-center', 'saving a tag from the catalogue must not navigate');
      assert.deepEqual(reads, inCatalogue);
      assert.deepEqual(posts[0].request, {id:'22',action:'meta',method:'POST',
        body:{label:'Edited from catalogue',cluster:'original',stage:'ready'}});
    }

    await card(22);
    await open('Meta',22); await label.fill('Denied draft'); await metaBtn.click(); await sent(write);
    await deliver(write++,403);
    assert.equal(await meta.locator('#amErr').isVisible(),true);
    assert.equal(await label.inputValue(),'Denied draft');
    assert.equal(await metaBtn.isEnabled(),true);
    await label.fill('Saved inside detail'); await metaBtn.click(); await sent(write);
    const refresh=page.waitForResponse(r=>r.url().endsWith('/account/22') && r.request().method()==='GET');
    await deliver(write++,200); await refresh;
    assert.equal(await meta.isVisible(),false);
    assert.equal(await page.evaluate(()=>STACK.at(-1)),'s-accdetail');

    await open('Note',22); await draft.fill('Denied note'); await noteBtn.click(); await sent(write);
    await deliver(write++,403);
    assert.equal(await note.locator('#antErr').isVisible(),true);
    assert.equal(await draft.inputValue(),'Denied note');
    assert.equal(await noteBtn.isEnabled(),true);
    await close(note);

    await card(11); await open('Meta',11); await label.fill('Original account only');
    await metaBtn.click(); await sent(write);
    await card(22);
    const beforeLate=[...reads];
    await deliver(write++,200);
    assert.equal(await page.evaluate(()=>window._accDetail.first_name),'Account 22');
    assert.deepEqual(reads,beforeLate,'the late metadata response must not refresh or alter another card');

    assert.equal(await page.locator('body').evaluate(el=>el.scrollWidth<=document.documentElement.clientWidth),true);
    assert.deepEqual(errors,[]);
    console.log(width,colorScheme,'catalogue route, same-card refresh, visible note/meta refusals passed');
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(out, { recursive: true, force: true });
}
